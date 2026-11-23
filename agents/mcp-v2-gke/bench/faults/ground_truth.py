# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Ground truth for the fault states, written to bench/state/ by the fault scripts.

The benchmark graders compare the agent's answers with these files; the model
never sees them. Standard library only.

Subcommands:
  rollout        Reads `kubectl get rs -l app=APP -o json` on stdin. The newest
                 revision is the bad one and the revision before it is the last
                 good one. Prints both and the env and image changes between them.
  burst          Reads `kubectl logs` of a log-burst Job on stdin, plus the Job
                 and Pod JSON. Counts the error lines, checks them against the
                 burst's own summary, and prints the window t0..t1 and the counts.
  finished-jobs  Reads `kubectl get jobs -o json` on stdin and prints the names of
                 the Jobs that completed or failed, one per line.
  get FIELD      Prints one top-level field of the JSON object on stdin.
  change         Reads a rollout state file (b.json, c.json) on stdin and prints
                 the first change as container, field, from and to, tab-separated.
"""
import argparse
import datetime as dt
import json
import sys

REVISION = "deployment.kubernetes.io/revision"
CHANGE_CAUSE = "kubernetes.io/change-cause"
BURST_COMPONENT = "log-burst"
UNSET = "<unset>"


class GroundTruthError(Exception):
    """The cluster state doesn't match what the fault script expected."""


def parse_time(ts):
    """Parse a Kubernetes timestamp such as 2026-11-16T18:00:03Z."""
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def format_time(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now():
    return format_time(dt.datetime.now(dt.timezone.utc))


# ---- rollout


def _containers(rs):
    spec = rs.get("spec", {}).get("template", {}).get("spec", {})
    return {c.get("name"): c for c in spec.get("containers", [])}


def _env(container):
    env = {}
    for e in container.get("env") or []:
        if "value" in e:
            env[e["name"]] = e["value"]
        elif "valueFrom" in e:
            env[e["name"]] = "<from " + ",".join(sorted(e["valueFrom"])) + ">"
        else:
            env[e["name"]] = ""
    return env


def template_changes(good, bad):
    """Image and env differences between two ReplicaSet pod templates."""
    changes = []
    good_c, bad_c = _containers(good), _containers(bad)
    for name in sorted(set(good_c) | set(bad_c)):
        g, b = good_c.get(name, {}), bad_c.get(name, {})
        if g.get("image") != b.get("image"):
            changes.append({"container": name, "field": "image", "from": g.get("image"), "to": b.get("image")})
        g_env, b_env = _env(g), _env(b)
        for key in sorted(set(g_env) | set(b_env)):
            if g_env.get(key) != b_env.get(key):
                changes.append({"container": name, "field": key, "from": g_env.get(key), "to": b_env.get(key)})
    return changes


def describe(change):
    """One change as "FIELD old -> new", for example "CACHE_MAX_ITEMS 64 -> 0"."""
    old = UNSET if change["from"] is None else change["from"]
    new = UNSET if change["to"] is None else change["to"]
    return f"{change['field']} {old} -> {new}"


def rollout_truth(rs_list, state, namespace, service, expect_field=None, expected_reason=None, recorded_at=None):
    revisions = []
    for rs in rs_list.get("items", []):
        rev = (rs.get("metadata", {}).get("annotations") or {}).get(REVISION)
        if rev is not None:
            revisions.append((int(rev), rs))
    if len(revisions) < 2:
        raise GroundTruthError(
            f"{service}: found {len(revisions)} revision(s); need the bad revision and the one before it"
        )
    revisions.sort(key=lambda r: r[0])
    (good_rev, good), (bad_rev, bad) = revisions[-2], revisions[-1]

    changes = template_changes(good, bad)
    if not changes:
        raise GroundTruthError(f"{service}: revisions {good_rev} and {bad_rev} have the same images and env")
    if expect_field:
        expected = [c for c in changes if c["field"] == expect_field]
        if not expected:
            raise GroundTruthError(
                f"{service}: expected {expect_field} to change between revisions {good_rev} and {bad_rev}; "
                f"the changes are: " + "; ".join(describe(c) for c in changes)
            )
        if len(expected) < len(changes):
            others = "; ".join(describe(c) for c in changes if c["field"] != expect_field)
            print(f"ground_truth: warning: revision {bad_rev} also changes: {others}", file=sys.stderr)
        changed_field = "; ".join(describe(c) for c in expected)
    else:
        changed_field = "; ".join(describe(c) for c in changes)

    truth = {
        "state": state,
        "namespace": namespace,
        "service": service,
        "bad_revision": bad_rev,
        "bad_replicaset": bad["metadata"]["name"],
        "bad_change_cause": (bad["metadata"].get("annotations") or {}).get(CHANGE_CAUSE, ""),
        "good_revision": good_rev,
        "good_replicaset": good["metadata"]["name"],
        "changed_field": changed_field,
        "changes": changes,
    }
    if expected_reason:
        truth["expected_reason"] = expected_reason
    truth["recorded_at"] = recorded_at or now()
    return truth


# ---- burst


def burst_entries(logs_text):
    """The error lines and any summary lines of log bursts in `kubectl logs` output."""
    lines, summaries = [], []
    for raw in logs_text.splitlines():
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict) or obj.get("component") != BURST_COMPONENT:
            continue
        if "summary" in obj:
            summaries.append(obj)
        elif obj.get("severity") == "ERROR":
            lines.append(obj)
    return lines, summaries


def count_lines(lines):
    by_type, by_tenant, by_both = {}, {}, {}
    for line in lines:
        error_type, tenant = line["error_type"], line["tenant"]
        by_type[error_type] = by_type.get(error_type, 0) + 1
        by_tenant[tenant] = by_tenant.get(tenant, 0) + 1
        cell = by_both.setdefault(error_type, {})
        cell[tenant] = cell.get(tenant, 0) + 1
    return {"total": len(lines), "by_error_type": by_type, "by_tenant": by_tenant, "by_type_and_tenant": by_both}


def _without_zeros(counts):
    """Counts with zero entries dropped, so a summary that lists empty cells still compares equal."""
    if isinstance(counts, dict):
        out = {}
        for key, value in counts.items():
            value = _without_zeros(value)
            if value not in (0, {}):
                out[key] = value
        return out
    return counts


def termination_summaries(pods):
    """Burst summaries that containers wrote to their termination message."""
    found = []
    for pod in pods.get("items", []):
        for status in pod.get("status", {}).get("containerStatuses") or []:
            for which in ("state", "lastState"):
                message = ((status.get(which) or {}).get("terminated") or {}).get("message", "").strip()
                if not message:
                    continue
                try:
                    obj = json.loads(message)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and obj.get("component") == BURST_COMPONENT and "summary" in obj:
                    found.append(obj)
    return found


def burst_truth(logs_text, job, pods, n, pad_seconds=30, recorded_at=None):
    lines, log_summaries = burst_entries(logs_text)
    burst_ids = sorted({str(line.get("burst_id")) for line in lines})
    if len(burst_ids) != 1:
        raise GroundTruthError(f"expected the lines of one burst, found burst ids {burst_ids or 'none'}")
    burst_id = burst_ids[0]
    seqs = sorted(line.get("seq", 0) for line in lines)
    if seqs != list(range(1, n + 1)):
        raise GroundTruthError(
            f"burst {burst_id}: expected {n} lines with seq 1..{n}, found {len(lines)} lines "
            f"(the logs may be cut short, or the Job ran more than once)"
        )
    counts = count_lines(lines)

    source, summaries = "termination-message", termination_summaries(pods)
    if not summaries:
        source, summaries = "log-line", log_summaries
    summaries = [s for s in summaries if s.get("burst_id") == burst_id]
    if summaries:
        stated = summaries[-1]["summary"]
        if _without_zeros(stated) != _without_zeros(counts):
            raise GroundTruthError(
                f"burst {burst_id}: the log lines count to {json.dumps(counts, sort_keys=True)}, "
                f"but the burst's summary says {json.dumps(stated, sort_keys=True)}"
            )
    else:
        source = "none"
        print(f"ground_truth: warning: burst {burst_id} has no summary; the counts come from the log lines only",
              file=sys.stderr)

    meta, status = job.get("metadata", {}), job.get("status", {})
    if not status.get("startTime") or not status.get("completionTime"):
        raise GroundTruthError(f"Job {meta.get('name')} has not completed")
    start, end = parse_time(status["startTime"]), parse_time(status["completionTime"])
    pad = dt.timedelta(seconds=pad_seconds)
    return {
        "state": f"d{n}",
        "namespace": meta.get("namespace", ""),
        "job": meta.get("name", ""),
        "burst_id": burst_id,
        "n": n,
        "t0": format_time(start - pad),
        "t1": format_time(end + pad),
        "job_start": format_time(start),
        "job_end": format_time(end),
        "counts": counts,
        "summary_source": source,
        "recorded_at": recorded_at or now(),
    }


# ---- jobs and fields


def finished_jobs(jobs):
    names = []
    for job in jobs.get("items", []):
        conditions = job.get("status", {}).get("conditions") or []
        if any(c.get("type") in ("Complete", "Failed") and c.get("status") == "True" for c in conditions):
            names.append(job["metadata"]["name"])
    return names


def first_change(state):
    """The first change in a rollout state file, as container, field, from, to (tab-separated)."""
    changes = state.get("changes") if isinstance(state, dict) else None
    if not changes:
        raise GroundTruthError("the state file has no changes")
    c = changes[0]
    return "\t".join(UNSET if c.get(k) is None else str(c.get(k)) for k in ("container", "field", "from", "to"))


def get_field(obj, field):
    if not isinstance(obj, dict) or field not in obj:
        raise GroundTruthError(f"no field {field!r} in the input")
    value = obj[field]
    return value if isinstance(value, str) else json.dumps(value)


# ---- command line


def _read_json(text, what):
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise GroundTruthError(f"{what} is not JSON: {e}") from e


def _load(path, what):
    with open(path, encoding="utf-8") as f:
        return _read_json(f.read(), what)


def main(argv=None, stdin=None, stdout=None):
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("rollout", help="bad and good revisions from `kubectl get rs -o json` on stdin")
    p.add_argument("--state", required=True)
    p.add_argument("--namespace", required=True)
    p.add_argument("--service", required=True)
    p.add_argument("--expect-field", help="env var (or 'image') the fault changed; fail if it didn't change")
    p.add_argument("--expected-reason", help="symptom to expect, for example OOMKilled")

    p = sub.add_parser("burst", help="window and exact counts from `kubectl logs` on stdin")
    p.add_argument("--n", type=int, required=True, help="number of lines the burst wrote")
    p.add_argument("--job", required=True, help="file with `kubectl get job NAME -o json`")
    p.add_argument("--pods", required=True, help="file with `kubectl get pods -l job-name=NAME -o json`")
    p.add_argument("--pad-seconds", type=int, default=30, help="widen the window by this much on each side")

    sub.add_parser("finished-jobs", help="names of completed or failed Jobs from `kubectl get jobs -o json` on stdin")

    p = sub.add_parser("get", help="one top-level field of the JSON object on stdin")
    p.add_argument("field")

    sub.add_parser("change", help="the first change in a rollout state file on stdin: container, field, from, to")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "rollout":
            truth = rollout_truth(_read_json(stdin.read(), "stdin"), args.state, args.namespace, args.service,
                                  args.expect_field, args.expected_reason)
            stdout.write(json.dumps(truth, indent=2) + "\n")
        elif args.cmd == "burst":
            truth = burst_truth(stdin.read(), _load(args.job, args.job), _load(args.pods, args.pods), args.n,
                                args.pad_seconds)
            stdout.write(json.dumps(truth, indent=2) + "\n")
        elif args.cmd == "finished-jobs":
            for name in finished_jobs(_read_json(stdin.read(), "stdin")):
                stdout.write(name + "\n")
        elif args.cmd == "change":
            stdout.write(first_change(_read_json(stdin.read(), "stdin")) + "\n")
        else:
            stdout.write(get_field(_read_json(stdin.read(), "stdin"), args.field) + "\n")
    except (GroundTruthError, KeyError, ValueError, OSError) as e:
        print(f"ground_truth: error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
