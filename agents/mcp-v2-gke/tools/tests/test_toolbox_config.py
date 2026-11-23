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

"""Consistency checks for MCP Toolbox's config, the seed SQL and the deploy overlay.

Fast and offline: toolbox/tools.yaml (kinds, the source, the tools and the
toolset that groups them), toolbox/seed.sql (the columns the tools read, the
runbook ids incidents point at), the Job templates, and the overlay that
tools/deploy_toolbox.sh renders in DRY_RUN mode (skipped without kubectl).
"""
import os
import pathlib
import re
import shutil
import subprocess

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
TOOLS_YAML = ROOT / "toolbox" / "tools.yaml"
SEED_SQL = ROOT / "toolbox" / "seed.sql"
TOOLSET = {"search_runbooks", "get_runbook", "recent_incidents"}
PARAM_TYPES = {"string", "integer", "float", "boolean", "array", "map"}
WRITE_SQL = re.compile(r"\b(insert|update|delete|merge|drop|alter|create|grant|revoke|truncate|copy|call|do)\b", re.I)


@pytest.fixture(scope="module")
def docs():
    with open(TOOLS_YAML, encoding="utf-8") as f:
        out = list(yaml.safe_load_all(f))
    assert all(isinstance(d, dict) for d in out), "every YAML document must be a mapping"
    return out


def by_kind(docs, kind):
    return {d["name"]: d for d in docs if d.get("kind") == kind}


def table_columns():
    """Columns per table, from the CREATE TABLE statements in seed.sql."""
    sql = SEED_SQL.read_text(encoding="utf-8")
    tables = {}
    for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", sql, re.S):
        tables[name] = {line.split()[0] for line in body.strip().splitlines() if line.strip()}
    return tables


def test_documents_have_known_kinds_and_unique_names(docs):
    kinds = [d.get("kind") for d in docs]
    assert set(kinds) == {"source", "tool", "toolset"}, kinds
    names = [(d["kind"], d["name"]) for d in docs]
    assert len(names) == len(set(names)), names
    for d in docs:
        assert d.get("name") and re.fullmatch(r"[a-z][a-z0-9_]*", d["name"]), d


def test_source_uses_iam_database_login(docs):
    sources = by_kind(docs, "source")
    assert list(sources) == ["runbooks"]
    src = sources["runbooks"]
    assert src["type"] == "cloud-sql-postgres"
    assert src["project"] == "${PROJECT_ID}" and src["region"] == "${REGION}"
    assert src["instance"] == "runbooks" and src["database"] == "runbooks"
    # IAM login: the service account's database user (its email without
    # .gserviceaccount.com) and no password.
    assert src["user"] == "toolbox@${PROJECT_ID}.iam"
    assert "password" not in src
    assert src.get("ipType", "public") == "public"


def test_tools_are_typed_read_only_and_use_the_source(docs):
    tools = by_kind(docs, "tool")
    assert set(tools) == TOOLSET
    columns = table_columns()
    for name, t in tools.items():
        assert t["type"] == "postgres-sql", name
        assert t["source"] == "runbooks", name
        assert len(t["description"].split()) >= 10, f"{name}: describe the tool for a model"
        ann = t.get("annotations") or {}
        assert ann.get("readOnlyHint") is True and ann.get("idempotentHint") is True, name
        assert ann.get("openWorldHint") is False, name
        params = t.get("parameters") or []
        assert params, name
        for p in params:
            assert p["type"] in PARAM_TYPES and p.get("description"), (name, p)
        stmt = t["statement"].strip()
        assert stmt.upper().startswith("SELECT"), name
        assert ";" not in stmt, f"{name}: one statement only"
        assert not WRITE_SQL.search(stmt), f"{name}: the statement must only read"
        # $1..$N line up with the parameters, so no parameter goes unused.
        used = {int(n) for n in re.findall(r"\$(\d+)", stmt)}
        assert used == set(range(1, len(params) + 1)), (name, used)
        # Toolbox substitutes ${NAME} with environment variables everywhere in
        # the file, so statements and descriptions must not contain it.
        assert "${" not in stmt and "${" not in t["description"], name
        # Every column the tool selects exists in the table it reads.
        m = re.match(r"SELECT (.*?)\s+FROM (\w+)", stmt, re.S | re.I)
        assert m, name
        selected = {c.strip() for c in m.group(1).split(",")}
        assert selected <= columns[m.group(2)], (name, selected - columns[m.group(2)])


def test_recent_incidents_limit_is_bounded(docs):
    limit = {p["name"]: p for p in by_kind(docs, "tool")["recent_incidents"]["parameters"]}["limit"]
    assert limit["type"] == "integer" and limit["default"] == 5
    assert limit["minValue"] == 1 and limit["maxValue"] == 20


def test_toolset_sre_lists_every_tool(docs):
    toolsets = by_kind(docs, "toolset")
    assert list(toolsets) == ["sre"]
    assert set(toolsets["sre"]["tools"]) == TOOLSET
    assert len(toolsets["sre"]["tools"]) == len(TOOLSET)


def test_seed_rows_reference_each_other():
    sql = SEED_SQL.read_text(encoding="utf-8")
    runbooks = re.findall(r"^\(\n  '(RB-\d+)',\n  '([^']*)'", sql, re.M)
    incidents = re.findall(r"^\('(INC-\d+)', '([a-z-]+)', '([^']+)', '([^']+)',", sql, re.M)
    refs = re.findall(r"', '(RB-\d+)'\)[,;]$", sql, re.M)
    ids = [r[0] for r in runbooks]
    assert len(ids) == 12 and len(set(ids)) == 12, ids
    assert ("RB-104", "Model server latency regression after rollout") in runbooks
    assert 25 <= len(incidents) <= 35 and len({i[0] for i in incidents}) == len(incidents)
    assert {i[1] for i in incidents} == {"gemma-serve", "chat-api", "loadgen"}
    assert len(refs) == len(incidents) and set(refs) <= set(ids), set(refs) - set(ids)
    for _, _, started, resolved in incidents:
        assert started < resolved, (started, resolved)
    # Read access goes to the IAM user given on the command line, and only SELECT.
    assert 'GRANT SELECT ON runbooks, incidents TO :"iam_user";' in sql
    assert not re.search(r"GRANT (INSERT|UPDATE|DELETE|ALL)", sql)


def test_seed_never_names_live_fault_settings():
    """Runbooks and incidents describe how to investigate, not the answer."""
    sql = SEED_SQL.read_text(encoding="utf-8")
    for marker in ("MAX_NUM_SEQS", "CACHE_MAX_ITEMS", "tenant-a", "tenant-b"):
        assert marker not in sql, marker


def test_job_templates_have_their_placeholders():
    seed = (ROOT / "k8s" / "toolbox" / "jobs" / "seed-job.yaml").read_text(encoding="utf-8")
    for p in ("__NAME__", "__INSTANCE__", "__IAM_USER__"):
        assert p in seed, p
    job = yaml.safe_load(seed)
    pod = job["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "toolbox"
    proxy = pod["initContainers"][0]
    assert proxy["restartPolicy"] == "Always" and proxy["image"].endswith(":2.28.0")
    env = {e["name"]: e for e in pod["containers"][0]["env"]}
    assert env["PGPASSWORD"]["valueFrom"]["secretKeyRef"] == {"name": "cloudsql-postgres", "key": "password"}
    assert env["PGUSER"]["value"] == "postgres"
    s1b = yaml.safe_load((ROOT / "k8s" / "toolbox" / "jobs" / "s1b-job.yaml").read_text(encoding="utf-8"))
    spec = s1b["spec"]["template"]["spec"]
    assert spec["serviceAccountName"] == "stateless-test"
    assert spec["containers"][0]["command"] == ["/app/mcpload", "s1b"]
    assert "--label=app=toolbox" in spec["containers"][0]["args"]


def render_overlay(tmp_path, route):
    """Run tools/deploy_toolbox.sh in DRY_RUN mode on a copy of the sample."""
    for d in ("infra", "tools", "toolbox", "k8s/toolbox"):
        shutil.copytree(ROOT / d, tmp_path / d, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "tests"))
    env = dict(os.environ, PROJECT_ID="example-project", REGION="us-west1", DRY_RUN="1",
               KUBECONFIG=os.devnull, TOOLBOX_ROUTE=route)
    env.pop("TOOLBOX_ALLOWED_HOST", None)
    env["PATH"] = os.path.expanduser("~/.local/bin") + os.pathsep + env.get("PATH", "")
    r = subprocess.run(["bash", str(tmp_path / "tools" / "deploy_toolbox.sh")], env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(r.stdout) if d}


@pytest.mark.skipif(not shutil.which("kubectl", path=os.path.expanduser("~/.local/bin") + os.pathsep + os.environ.get("PATH", "")),
                    reason="kubectl not found")
@pytest.mark.parametrize("route", ["rewrite", "prefix"])
def test_deploy_overlay(tmp_path, route):
    objs = render_overlay(tmp_path, route)
    cms = [d for (kind, _), d in objs.items() if kind == "ConfigMap"]
    assert len(cms) == 1 and cms[0]["metadata"]["name"].startswith("toolbox-config-")
    assert cms[0]["data"]["tools.yaml"] == TOOLS_YAML.read_text(encoding="utf-8")
    dep = objs[("Deployment", "toolbox")]
    pod = dep["spec"]["template"]["spec"]
    c = pod["containers"][0]
    env = {e["name"]: e["value"] for e in c["env"]}
    assert env == {"GATEWAY_HOST": "GATEWAY_ADDRESS", "PROJECT_ID": "example-project", "REGION": "us-west1"}
    assert "--allowed-hosts=$(GATEWAY_HOST)" in c["args"]
    assert pod["volumes"][0]["configMap"]["name"] == cms[0]["metadata"]["name"]
    sa = objs[("ServiceAccount", "toolbox")]
    assert sa["metadata"]["annotations"]["iam.gke.io/gcp-service-account"] == "toolbox@example-project.iam.gserviceaccount.com"
    rule = objs[("HTTPRoute", "toolbox")]["spec"]["rules"]
    assert len(rule) == 1
    path = rule[0]["matches"][0]["path"]
    if route == "rewrite":
        assert path == {"type": "PathPrefix", "value": "/toolbox/mcp"}
        assert rule[0]["filters"][0]["urlRewrite"]["path"]["replacePrefixMatch"] == "/mcp/sre"
    else:
        assert path == {"type": "PathPrefix", "value": "/mcp/sre"} and "filters" not in rule[0]
    assert rule[0]["backendRefs"] == [{"name": "toolbox", "port": 5000}]
