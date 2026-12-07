# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""CLI subcommands for the Glowworm V2 Lifted Evidence Cuts Memory Box (`glowworm cuts ...`)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Callable, Dict, List, Optional

from .cuts import (
    AUTHORITY_RANK,
    BaseVoiceConfig,
    CoreCap,
    CutValidationError,
    DEFAULT_CORE_MAX_CHARS,
    DEFAULT_CORE_MAX_ITEMS,
    GUARD_KINDS,
    LEAF_KINDS,
    SOURCE_ROLES,
    add_cut,
    add_cuts_batch,
    add_guard,
    build_brief,
    build_inspect_summary,
    format_inspect_report,
    ingest_source,
    init_ledger,
    load_ledger,
    query_cuts,
    resolve_effective_profile,
    save_ledger,
    transport_source,
)

_EXIT_2_ERROR_CODES = {"LEDGER_NOT_FOUND", "CORRUPT_LEDGER", "INVALID_ARGUMENTS"}
_JSON_DEFAULT_SUBCOMMANDS = {"brief", "query", "resolve-profile"}

CUTS_BATCH_SCHEMA_EXAMPLE: Dict[str, Any] = {
    "ok": True,
    "description": (
        "Pass a JSON array of cut objects to `glowworm cuts add-batch <article-id> --file batch.json --json`. "
        "Each cut puts kind-specific fields inside nested `payload`, and source-anchored cuts (`evidence`, `quote`) "
        "include top-level `source_uri` and verbatim `excerpt` (plus optional `source_text` + `source_role` to "
        "auto-ingest new research URLs atomically in the same call). For `evidence` cuts, set `payload.metric` "
        "ONLY for quantified numeric figures (leave `metric` omitted or \"\" for non-numeric provenance facts), "
        "and include every citable technical detail inside `payload.claim` or `payload.qualifier` (not solely "
        "inside `source_text`) because Chair 1 reviews the slimmed `cuts_brief`."
    ),
    "examples": [
        {
            "kind": "evidence",
            "authority": "author_directive",
            "source_uri": "https://arxiv.org/abs/2609.21650",
            "source_text": "SynthDemo-RL achieved 94.2% task success across 120 simulated assembly runs.",
            "source_role": "research_notes",
            "excerpt": "SynthDemo-RL achieved 94.2% task success across 120 simulated assembly runs.",
            "core": True,
            "payload": {
                "claim": "SynthDemo-RL achieved 94.2% task success in simulation.",
                "metric": "94.2%",
                "qualifier": "across 120 simulated assembly runs",
                "required_terms": ["simulated"],
            },
        },
        {
            "kind": "quote",
            "authority": "author_directive",
            "source_uri": "gdoc://DOC_ID/t.0",
            "excerpt": "We cut onboarding latency in half without adding headcount.",
            "payload": {
                "quote": "We cut onboarding latency in half without adding headcount.",
                "speaker": "Alex Rivera",
                "title": "VP of Engineering",
                "org": "Acme Robotics",
            },
        },
        {
            "kind": "rule",
            "authority": "publisher_policy",
            "core": True,
            "payload": {
                "instruction": "Keep the opening anchored on production reliability.",
                "scope": "opening",
                "must_include": ["Vertex AI"],
                "must_avoid": ["magic"],
            },
        },
        {
            "kind": "prohibition",
            "authority": "publisher_policy",
            "payload": {
                "claim_or_entity": "Unannounced Q4 pricing",
                "reason": "Pending legal sign-off.",
                "forbidden_terms": ["Q4 pricing"],
            },
        },
        {
            "kind": "voice_anchor",
            "authority": "author_directive",
            "source_uri": "gdoc://DOC_ID/t.0",
            "excerpt": "How do you train a robot without breaking hardware?",
            "payload": {
                "text": "How do you train a robot without breaking hardware?",
                "why": "Signature direct opening question.",
                "preserve_terms": ["breaking hardware"],
            },
        },
        {
            "kind": "delta",
            "authority": "author_directive",
            "payload": {
                "field": "soft_max_words",
                "value": 1600,
            },
        },
    ],
}

_ADD_BATCH_HELP_EPILOG = """Example JSON array (`--file batch.json` or `--stdin`):
  [
    {
      "kind": "evidence",
      "authority": "author_directive",
      "source_uri": "https://example.org/benchmark",
      "source_text": "Throughput rose 3.2x on TPU v5p.",
      "source_role": "research_notes",
      "excerpt": "Throughput rose 3.2x on TPU v5p.",
      "payload": {
        "claim": "Throughput rose 3.2x on TPU v5p.",
        "metric": "3.2x",
        "qualifier": "on TPU v5p",
        "required_terms": ["TPU v5p"]
      }
    }
  ]

Run `glowworm cuts add-batch --schema` to print full JSON examples for all 6 cut kinds.
"""


def _add_shared_memory_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--memory-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help="Override ledger directory (defaults to GLOWWORM_MEMORY_DIR or <repo>/memory).",
    )


def _add_text_input_group(parser: argparse.ArgumentParser, label: str) -> None:
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--file", type=Path, help=f"Path to {label} file.")
    group.add_argument("--stdin", action="store_true", help=f"Read {label} from stdin.")


def register_cuts_subparser(subparsers: Any) -> None:
    """Register `glowworm cuts <subcommand>` onto the main CLI parser."""
    cuts_p = subparsers.add_parser(
        "cuts",
        help="Manage per-article Lifted Evidence Cuts Memory Box ledgers.",
    )
    cuts_p.add_argument(
        "--memory-dir",
        type=Path,
        default=None,
        help="Override ledger directory (defaults to GLOWWORM_MEMORY_DIR or <repo>/memory).",
    )
    cuts_sub = cuts_p.add_subparsers(dest="cuts_command", required=True)

    # 1. init
    p_init = cuts_sub.add_parser("init", help="Initialize a new per-article .cuts.json ledger.")
    p_init.add_argument("article_id", help="Validated article slug (e.g., gemini-drift-post).")
    _add_shared_memory_dir(p_init)
    p_init.add_argument("--voice", default="executive", choices=["executive", "technical", "blend"])
    p_init.add_argument("--executive-weight", type=float, default=None)
    p_init.add_argument("--technical-weight", type=float, default=None)
    p_init.add_argument("--mix", type=str, default=None)
    p_init.add_argument("--core-max-items", type=int, default=DEFAULT_CORE_MAX_ITEMS)
    p_init.add_argument("--core-max-chars", type=int, default=DEFAULT_CORE_MAX_CHARS)
    init_mode = p_init.add_mutually_exclusive_group()
    init_mode.add_argument("--force", action="store_true", help="Overwrite an existing ledger.")
    init_mode.add_argument(
        "--unique",
        action="store_true",
        help="If the slug already exists, auto-suffix with -YYYYMMDD (or -2, -3) instead of failing.",
    )
    p_init.add_argument("--json", action="store_true", help="Output machine-readable JSON.")

    # 2. ingest-source
    p_ing = cuts_sub.add_parser("ingest-source", help="Ingest revision 1 of a source document.")
    p_ing.add_argument("article_id")
    _add_shared_memory_dir(p_ing)
    p_ing.add_argument("--uri", required=True, help="Canonical source URI (e.g., gdoc://DOC/t.0, file://notes.md).")
    p_ing.add_argument(
        "--role",
        default="reference",
        choices=list(SOURCE_ROLES),
        help=(
            "Source role: 'root_draft' (author's own draft), 'reference' (verbatim external material "
            "checked for >=10-word unattributed copying), or 'research_notes' (agent-synthesized notes "
            "from reputable web sources grounded for metrics without self-plagiarism false positives)."
        ),
    )
    _add_text_input_group(p_ing, "source text")
    p_ing.add_argument("--json", action="store_true")

    # 3. add-batch
    p_batch = cuts_sub.add_parser(
        "add-batch",
        help="Atomically validate and append a JSON array of cuts.",
        epilog=_ADD_BATCH_HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_batch.add_argument("article_id", nargs="?", default=None, help="Article ID (omit when using --schema).")
    _add_shared_memory_dir(p_batch)
    batch_in = p_batch.add_mutually_exclusive_group(required=False)
    batch_in.add_argument("--file", type=Path, help="Path to JSON cut batch file.")
    batch_in.add_argument("--stdin", action="store_true", help="Read JSON cut batch from stdin.")
    batch_in.add_argument("--schema", action="store_true", help="Print the canonical JSON batch schema and exit.")
    p_batch.add_argument("--json", action="store_true")

    # 4. add
    p_add = cuts_sub.add_parser("add", help="Validate and append a single cut.")
    p_add.add_argument("article_id")
    _add_shared_memory_dir(p_add)
    p_add.add_argument("--kind", required=True, choices=list(LEAF_KINDS))
    p_add.add_argument("--authority", required=True, choices=list(AUTHORITY_RANK.keys()))
    p_add.add_argument("--core", action="store_true", help="Nominate cut for the standing Core slice.")
    p_add.add_argument("--topic", dest="topic_key", default=None)
    p_add.add_argument("--speaker", default=None)
    p_add.add_argument("--source-uri", default=None)
    p_add.add_argument("--excerpt", default=None)
    p_add.add_argument("--occurrence", type=int, default=1)
    p_add.add_argument("--comment-id", default=None)
    p_add.add_argument("--supersedes", default=None)
    p_add.add_argument("--supersedes-reason", default="Superseded by newer cut")
    p_add.add_argument("--payload-json", default=None, help="Raw JSON object payload (overrides convenience flags).")
    # Kind convenience flags
    p_add.add_argument("--field", default=None, help="[delta] VoiceProfile field or banned_terms/required_terms.")
    p_add.add_argument("--value-json", default=None, help="[delta] JSON-encoded field value.")
    p_add.add_argument("--claim", default=None, help="[evidence] Factual claim statement.")
    p_add.add_argument("--metric", default=None, help="[evidence] Quantified metric.")
    p_add.add_argument("--qualifier", default=None, help="[evidence] Mandatory non-erasable qualifier.")
    p_add.add_argument("--required-term", action="append", default=None, help="[evidence] Repeatable required term.")
    p_add.add_argument("--quote", default=None, help="[quote] Verbatim quote text.")
    p_add.add_argument("--title", default=None, help="[quote] Speaker title.")
    p_add.add_argument("--org", default=None, help="[quote] Speaker organization.")
    p_add.add_argument("--instruction", default=None, help="[rule] Editorial directive.")
    p_add.add_argument("--scope", default=None, help="[rule] Scope (e.g., opening, beat_6, global).")
    p_add.add_argument("--must-include", action="append", default=None, help="[rule] Repeatable required term.")
    p_add.add_argument("--must-avoid", action="append", default=None, help="[rule] Repeatable avoided term.")
    p_add.add_argument("--claim-or-entity", default=None, help="[prohibition] Forbidden claim or unapproved entity.")
    p_add.add_argument("--reason", default=None, help="[prohibition] Reason claim/entity is forbidden.")
    p_add.add_argument("--forbidden-term", action="append", default=None, help="[prohibition] Repeatable forbidden term.")
    p_add.add_argument("--text", default=None, help="[voice_anchor] Original author voice line to protect.")
    p_add.add_argument("--why", default=None, help="[voice_anchor] Why this voice line matters.")
    p_add.add_argument("--preserve-term", action="append", default=None, help="[voice_anchor] Repeatable distinctive phrase to keep.")
    p_add.add_argument("--json", action="store_true")

    # 5. guard
    p_grd = cuts_sub.add_parser("guard", help="Add an explicit defeater or conflict-resolution guard.")
    p_grd.add_argument("article_id")
    _add_shared_memory_dir(p_grd)
    p_grd.add_argument("--kind", required=True, choices=list(GUARD_KINDS))
    p_grd.add_argument("--target", required=True, help="Target cut ID.")
    p_grd.add_argument("--defeater", default=None, help="Defeater/winner cut ID (omit for retraction).")
    p_grd.add_argument("--authority", required=True, choices=list(AUTHORITY_RANK.keys()))
    p_grd.add_argument("--reason", required=True)
    p_grd.add_argument("--json", action="store_true")

    # 6. transport
    p_tr = cuts_sub.add_parser("transport", help="Advance a source to rev+1 and transport untouched cuts.")
    p_tr.add_argument("article_id")
    _add_shared_memory_dir(p_tr)
    p_tr.add_argument("--uri", required=True)
    _add_text_input_group(p_tr, "updated source text")
    p_tr.add_argument("--json", action="store_true")

    # 7. brief (JSON by default)
    p_br = cuts_sub.add_parser("brief", help="Output compact one-shot JSON wake-up / handoff packet.")
    p_br.add_argument("article_id")
    _add_shared_memory_dir(p_br)
    p_br.add_argument("--include-advisory", action="store_true")
    p_br.add_argument("--core-only", action="store_true")
    p_br.add_argument("--fail-on-blockers", action="store_true")
    p_br.add_argument(
        "--compact",
        action="store_true",
        help="Emit a condensed brief omitting source hashes, spans, timestamps, and verbose profile defaults.",
    )

    # 8. query (JSON by default)
    p_q = cuts_sub.add_parser("query", help="Query evaluated cuts with optional filters (JSON).")
    p_q.add_argument("article_id")
    _add_shared_memory_dir(p_q)
    p_q.add_argument("--status", default=None, choices=["active", "binding", "contested", "stale", "advisory", "inactive"])
    p_q.add_argument("--kind", default=None, choices=list(LEAF_KINDS))
    p_q.add_argument("--authority", default=None, choices=list(AUTHORITY_RANK.keys()))
    p_q.add_argument("--topic", default=None)
    p_q.add_argument("--core-only", action="store_true")

    # 9. resolve-profile (JSON by default)
    p_rp = cuts_sub.add_parser("resolve-profile", help="Reconstruct effective VoiceProfile JSON from ledger.")
    p_rp.add_argument("article_id")
    _add_shared_memory_dir(p_rp)

    # 10. inspect (read-only human or JSON summary)
    p_ins = cuts_sub.add_parser("inspect", help="Print read-only ledger summary to stdout (writes zero files).")
    p_ins.add_argument("article_id")
    _add_shared_memory_dir(p_ins)
    p_ins.add_argument("--json", action="store_true", help="Output machine-readable JSON.")


def _read_text_input(args: argparse.Namespace) -> str:
    if getattr(args, "stdin", False):
        return sys.stdin.read()
    path: Path = args.file
    if not path.exists():
        raise FileNotFoundError(f"Input file not found: {path}")
    return path.read_text(encoding="utf-8")


def _emit_json(data: Dict[str, Any]) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _emit_error(code: str, message: str, *, json_mode: bool, details: Optional[List[Dict[str, Any]]] = None) -> None:
    if json_mode:
        _emit_json({"ok": False, "error_code": code, "message": message, "details": details or []})
    else:
        print(f"Error [{code}]: {message}", file=sys.stderr)
        for item in details or []:
            print(f"  - {item}", file=sys.stderr)


def _build_payload_from_add_args(args: argparse.Namespace) -> Dict[str, Any]:
    if args.payload_json is not None:
        raw = json.loads(args.payload_json)
        if not isinstance(raw, dict):
            raise CutValidationError("INVALID_PAYLOAD", "--payload-json must decode to a JSON object.")
        return raw

    kind = args.kind
    if kind == "delta":
        if args.value_json is None:
            raise CutValidationError("INVALID_PAYLOAD", "delta requires --value-json (or --payload-json).")
        return {"field": args.field, "value": json.loads(args.value_json)}
    if kind == "evidence":
        return {
            "claim": args.claim,
            "metric": args.metric,
            "qualifier": args.qualifier if args.qualifier is not None else "",
            "required_terms": args.required_term or [],
        }
    if kind == "quote":
        return {
            "quote": args.quote,
            "speaker": args.speaker,
            "title": args.title,
            "org": args.org,
        }
    if kind == "rule":
        return {
            "instruction": args.instruction,
            "scope": args.scope,
            "must_include": args.must_include or [],
            "must_avoid": args.must_avoid or [],
        }
    if kind == "voice_anchor":
        return {
            "text": args.text,
            "why": args.why,
            "preserve_terms": args.preserve_term or [],
        }
    return {
        "claim_or_entity": args.claim_or_entity,
        "reason": args.reason,
        "forbidden_terms": args.forbidden_term or [],
    }


def handle_cuts_command(
    args: argparse.Namespace,
    *,
    parse_mix_fn: Optional[Callable[[Optional[str]], Optional[Dict[str, str]]]] = None,
) -> int:
    """Execute a parsed `glowworm cuts ...` command and return process exit code (0/1/2)."""
    sub = args.cuts_command
    json_mode = bool(getattr(args, "json", False)) or (sub in _JSON_DEFAULT_SUBCOMMANDS)
    memory_dir: Optional[Path] = getattr(args, "memory_dir", None)

    try:
        if sub == "init":
            mix_dict = parse_mix_fn(args.mix) if (parse_mix_fn and args.mix) else None
            base_voice = BaseVoiceConfig(
                voice=args.voice,
                executive_weight=args.executive_weight,
                technical_weight=args.technical_weight,
                mix=mix_dict,
            )
            core_cap = CoreCap(max_items=args.core_max_items, max_chars=args.core_max_chars)
            ledger, path = init_ledger(
                args.article_id,
                base_voice=base_voice,
                core_cap=core_cap,
                memory_dir=memory_dir,
                force=args.force,
                unique=args.unique,
            )
            if json_mode:
                _emit_json({"ok": True, "article_id": ledger.article_id, "path": str(path)})
            else:
                print(f"Initialized Glowworm ledger '{ledger.article_id}' at {path}")
            return 0

        if sub == "ingest-source":
            ledger = load_ledger(args.article_id, memory_dir=memory_dir)
            text = _read_text_input(args)
            snap = ingest_source(ledger, args.uri, text, role=args.role)
            save_ledger(ledger, memory_dir=memory_dir)
            if json_mode:
                _emit_json({
                    "ok": True,
                    "uri": snap.uri,
                    "role": snap.role,
                    "revision": snap.revision,
                    "paragraph_count": len(snap.paragraphs),
                    "doc_sha256": snap.doc_sha256,
                })
            else:
                print(f"Ingested '{snap.uri}' (role={snap.role}, rev {snap.revision}, {len(snap.paragraphs)} paragraphs)")
            return 0

        if sub == "add-batch":
            if getattr(args, "schema", False):
                _emit_json(CUTS_BATCH_SCHEMA_EXAMPLE)
                return 0
            if not args.article_id:
                raise CutValidationError(
                    "INVALID_ARGUMENTS",
                    "article_id is required unless --schema is passed.",
                )
            if not getattr(args, "stdin", False) and getattr(args, "file", None) is None:
                raise CutValidationError(
                    "INVALID_ARGUMENTS",
                    "Provide --file <batch.json> or --stdin (or pass --schema to view the expected JSON shape).",
                )
            ledger = load_ledger(args.article_id, memory_dir=memory_dir)
            raw_text = _read_text_input(args)
            items = json.loads(raw_text)
            before_sources = set(ledger.sources.keys())
            leaves, guards = add_cuts_batch(ledger, items)
            auto_ingested = [uri for uri in ledger.sources.keys() if uri not in before_sources]
            save_ledger(ledger, memory_dir=memory_dir)
            warnings: List[str] = []
            for leaf in leaves:
                if leaf.kind == "evidence":
                    metric = (leaf.payload or {}).get("metric")
                    if isinstance(metric, str) and metric.strip() and not any(ch.isdigit() for ch in metric):
                        warnings.append(
                            f"Cut {leaf.id}: evidence metric '{metric}' contains no digits; non-numeric words "
                            "can trigger false QUALIFIER_ERASED matches on unrelated phrases (use a concrete number "
                            "or omit metric)."
                        )
            if json_mode:
                out_payload: Dict[str, Any] = {
                    "ok": True,
                    "added_ids": [leaf.id for leaf in leaves],
                    "guard_ids": [guard.id for guard in guards],
                    "auto_ingested_sources": auto_ingested,
                }
                if warnings:
                    out_payload["warnings"] = warnings
                _emit_json(out_payload)
            else:
                src_note = f", auto-ingested {len(auto_ingested)} source(s)" if auto_ingested else ""
                print(f"Added {len(leaves)} cut(s) and {len(guards)} guard(s){src_note} to '{ledger.article_id}'")
                for w in warnings:
                    print(f"  Warning: {w}", file=sys.stderr)
            return 0

        if sub == "add":
            ledger = load_ledger(args.article_id, memory_dir=memory_dir)
            payload = _build_payload_from_add_args(args)
            leaf, guard = add_cut(
                ledger,
                kind=args.kind,
                authority=args.authority,
                payload=payload,
                speaker=args.speaker,
                topic_key=args.topic_key,
                core=args.core,
                source_uri=args.source_uri,
                excerpt=args.excerpt,
                occurrence=args.occurrence,
                comment_id=args.comment_id,
                supersedes=args.supersedes,
                supersedes_reason=args.supersedes_reason,
            )
            save_ledger(ledger, memory_dir=memory_dir)
            if json_mode:
                _emit_json({"ok": True, "id": leaf.id, "guard_id": guard.id if guard else None})
            else:
                print(f"Added {leaf.kind} cut '{leaf.id}' to '{ledger.article_id}'")
            return 0

        if sub == "guard":
            ledger = load_ledger(args.article_id, memory_dir=memory_dir)
            guard = add_guard(
                ledger,
                kind=args.kind,
                target_id=args.target,
                defeater_id=args.defeater,
                authority=args.authority,
                reason=args.reason,
            )
            save_ledger(ledger, memory_dir=memory_dir)
            if json_mode:
                _emit_json({"ok": True, "guard_id": guard.id})
            else:
                print(f"Added {guard.kind} guard '{guard.id}' targeting '{guard.target_id}'")
            return 0

        if sub == "transport":
            ledger = load_ledger(args.article_id, memory_dir=memory_dir)
            new_text = _read_text_input(args)
            res = transport_source(ledger, args.uri, new_text)
            save_ledger(ledger, memory_dir=memory_dir)
            if json_mode:
                _emit_json(res.to_dict())
            else:
                print(
                    f"Transported '{res.uri}' to rev {res.revision}: "
                    f"{len(res.transported_ids)} transported, {len(res.stale_ids)} stale"
                )
            return 0

        if sub == "brief":
            ledger = load_ledger(args.article_id, memory_dir=memory_dir)
            packet = build_brief(
                ledger,
                include_advisory=args.include_advisory,
                core_only=args.core_only,
            )
            if getattr(args, "compact", False):
                def _slim_item(item: Dict[str, Any]) -> Dict[str, Any]:
                    out: Dict[str, Any] = {
                        "id": item.get("id"),
                        "authority": item.get("authority"),
                        "payload": item.get("payload") or {},
                    }
                    if item.get("core"):
                        out["core"] = True
                    src = item.get("source")
                    if isinstance(src, dict) and src.get("uri"):
                        out["source_uri"] = src["uri"]
                    return out

                binding_full = packet.get("binding") or {}
                eff = packet.get("effective_profile") or {}
                packet = {
                    "ok": True,
                    "article_id": packet.get("article_id"),
                    "has_blockers": bool(packet.get("has_blockers", False)),
                    "voice": eff.get("voice_profile") or ledger.base_voice.voice,
                    "binding_counts": {k: len(v or []) for k, v in binding_full.items()},
                    "binding": {
                        k: [_slim_item(c) for c in (v or [])]
                        for k, v in binding_full.items()
                        if v
                    },
                    "contested": [_slim_item(c) for c in (packet.get("contested") or [])],
                    "stale": [_slim_item(c) for c in (packet.get("stale") or [])],
                    "advisory_count": packet.get("advisory_count", 0),
                    "source_count": len(packet.get("sources") or {}),
                }
            _emit_json(packet)
            if args.fail_on_blockers and packet["has_blockers"]:
                return 1
            return 0

        if sub == "query":
            ledger = load_ledger(args.article_id, memory_dir=memory_dir)
            items = query_cuts(
                ledger,
                status=args.status,
                kind=args.kind,
                authority=args.authority,
                topic=args.topic,
                core_only=args.core_only,
            )
            _emit_json({
                "ok": True,
                "article_id": ledger.article_id,
                "count": len(items),
                "items": items,
            })
            return 0

        if sub == "resolve-profile":
            ledger = load_ledger(args.article_id, memory_dir=memory_dir)
            eff = resolve_effective_profile(ledger)
            out = {"ok": True, **eff.to_dict()}
            _emit_json(out)
            return 0

        if sub == "inspect":
            ledger = load_ledger(args.article_id, memory_dir=memory_dir)
            if json_mode:
                _emit_json(build_inspect_summary(ledger))
            else:
                print(format_inspect_report(ledger))
            return 0

        _emit_error("INVALID_COMMAND", f"Unknown cuts subcommand '{sub}'.", json_mode=json_mode)
        return 2

    except CutValidationError as exc:
        _emit_error(exc.code, exc.message, json_mode=json_mode, details=exc.details)
        return 2 if exc.code in _EXIT_2_ERROR_CODES else 1
    except (FileNotFoundError, OSError, json.JSONDecodeError, ValueError) as exc:
        _emit_error("CLI_INPUT_ERROR", str(exc), json_mode=json_mode)
        return 2
