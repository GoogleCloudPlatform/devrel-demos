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
"""Deterministic, safe memory compaction for older Glowworm Newsroom projects.

Shrinks older `memory/<article-id>.cuts.json` and `memory/<article-id>.critic.json`
files in place while strictly protecting the active/current project, preserving
original mtimes, preserving full `evaluate_ledger` / `evolve mine` compatibility,
and rejecting symlinks or path escapes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import stat
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Set

from .critic import (
    CriticError,
    CriticHistory,
    CriticRound,
    load_critic_history,
    summarize_critic_history,
)
from .cuts import (
    ARTICLE_ID_RE,
    CutLedger,
    CutValidationError,
    ParagraphChunk,
    _validate_article_id_format,
    load_ledger,
    resolve_memory_dir,
)
from .newsroom import NEWSROOM_SESSION_FILENAME


MAX_COMPACT_SUMMARY_CHARS = 320
MAX_COMPACT_ERROR_TEXT_CHARS = 280
MAX_COMPACT_ERROR_EXCERPT_CHARS = 160
MAX_COMPACT_WARNING_TEXT_CHARS = 200
MAX_COMPACT_WARNING_EXCERPT_CHARS = 120
MAX_COMPACT_WARNINGS_PER_ROUND = 5


def _trim_text(text: Any, max_chars: int) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(1, max_chars - 3)].rstrip() + "..."


def _is_safe_memory_file(path: Path, base_resolved: Path) -> bool:
    """Return True only when `path` is a regular non-symlink file strictly inside `base_resolved`."""
    try:
        lst = path.lstat()
    except OSError:
        return False
    if not stat.S_ISREG(lst.st_mode):
        return False
    try:
        resolved = path.resolve()
    except OSError:
        return False
    if not resolved.is_relative_to(base_resolved) or resolved == base_resolved:
        return False
    return True


def _is_valid_json_object_file(path: Path) -> bool:
    """Return True when `path` parses as a JSON object (prevents corrupt files from claiming keep_latest)."""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return isinstance(parsed, dict)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False


def _atomic_write_compact_json(
    target: Path,
    serialized: str,
    *,
    preserve_atime_ns: int,
    preserve_mtime_ns: int,
) -> None:
    """Atomically replace `target` with `serialized` (0o600 on POSIX) and restore original timestamps."""
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            if os.name == "posix" and hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), 0o600)
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        os.utime(tmp_path, ns=(preserve_atime_ns, preserve_mtime_ns))
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _read_active_session_article_id(base_dir: Path, base_resolved: Path, warnings: List[str]) -> Optional[str]:
    session_path = base_dir / NEWSROOM_SESSION_FILENAME
    if not session_path.exists() and not session_path.is_symlink():
        return None
    if not _is_safe_memory_file(session_path, base_resolved):
        warnings.append(f"Skipped unsafe session file '{NEWSROOM_SESSION_FILENAME}'.")
        return None
    try:
        raw = json.loads(session_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        warnings.append(f"Could not read active session file '{NEWSROOM_SESSION_FILENAME}': {exc}")
        return None
    if not isinstance(raw, dict):
        return None
    if not bool(raw.get("active", False)):
        return None
    art = raw.get("article_id")
    if isinstance(art, str) and ARTICLE_ID_RE.match(art.strip()):
        return art.strip()
    return None


def _compact_ledger_dict(ledger: CutLedger) -> Dict[str, Any]:
    """Strip unreferenced source paragraphs and clear raw text on kept hash stubs without causing staleness."""
    referenced_hashes: Set[str] = set()
    for leaf in ledger.leaves:
        for h in leaf.source.paragraph_hashes:
            if h:
                referenced_hashes.add(h)

    compacted_sources: Dict[str, Any] = {}
    for uri, snap in ledger.sources.items():
        kept_stubs = [
            ParagraphChunk(
                index=p.index,
                sha256=p.sha256,
                start_char=p.start_char,
                end_char=p.end_char,
                text="",
            ).to_dict()
            for p in snap.paragraphs
            if p.sha256 in referenced_hashes
        ]
        compacted_sources[uri] = {
            "uri": snap.uri,
            "role": snap.role,
            "revision": snap.revision,
            "doc_sha256": snap.doc_sha256,
            "ingested_at": snap.ingested_at,
            "paragraphs": kept_stubs,
        }

    return {
        "schema_version": ledger.schema_version,
        "article_id": ledger.article_id,
        "created_at": ledger.created_at,
        "updated_at": ledger.updated_at,
        "base_voice": ledger.base_voice.to_dict(),
        "core_cap": ledger.core_cap.to_dict(),
        "sources": compacted_sources,
        "leaves": [leaf.to_dict() for leaf in ledger.leaves],
        "guards": [guard.to_dict() for guard in ledger.guards],
    }


def _compact_critic_round(rnd: CriticRound) -> Dict[str, Any]:
    """Condense a stored CriticRound while preserving scores, chair splits, errors, and mining signal."""
    ts = dict(rnd.trust_score)
    ts.pop("category_deductions", None)

    compact_findings: List[Dict[str, Any]] = []
    warnings_kept = 0
    for f in rnd.blocking_findings:
        if not isinstance(f, dict):
            continue
        sev = str(f.get("severity") or "warning").lower()
        if sev == "error":
            compact_findings.append(
                {
                    "gate": str(f.get("gate") or ""),
                    "severity": "error",
                    "issue": _trim_text(f.get("issue"), MAX_COMPACT_ERROR_TEXT_CHARS),
                    "fix": _trim_text(f.get("fix"), MAX_COMPACT_ERROR_TEXT_CHARS),
                    "excerpt": (
                        _trim_text(f.get("excerpt"), MAX_COMPACT_ERROR_EXCERPT_CHARS)
                        if f.get("excerpt") is not None
                        else None
                    ),
                }
            )
        elif warnings_kept < MAX_COMPACT_WARNINGS_PER_ROUND:
            warnings_kept += 1
            compact_findings.append(
                {
                    "gate": str(f.get("gate") or ""),
                    "severity": sev,
                    "issue": _trim_text(f.get("issue"), MAX_COMPACT_WARNING_TEXT_CHARS),
                    "fix": _trim_text(f.get("fix"), MAX_COMPACT_WARNING_TEXT_CHARS),
                    "excerpt": (
                        _trim_text(f.get("excerpt"), MAX_COMPACT_WARNING_EXCERPT_CHARS)
                        if f.get("excerpt") is not None
                        else None
                    ),
                }
            )

    d = rnd.to_dict()
    d["trust_score"] = ts
    d["blocking_findings"] = compact_findings
    d["summary"] = _trim_text(rnd.summary, MAX_COMPACT_SUMMARY_CHARS)
    return d


def _compact_critic_history_dict(history: CriticHistory) -> Dict[str, Any]:
    """Keep best + final critic rounds (1 round if final == best) with condensed findings and summaries."""
    rounds = history.rounds
    if not rounds:
        kept_rounds: List[CriticRound] = []
    elif len(rounds) == 1:
        kept_rounds = [rounds[0]]
    else:
        summary = summarize_critic_history(rounds)
        best_iter = summary.get("best_iteration")
        final_round = rounds[-1]
        best_round = next((r for r in rounds if r.iteration == best_iter), final_round)
        if best_round.iteration == final_round.iteration:
            kept_rounds = [final_round]
        else:
            kept_rounds = sorted([best_round, final_round], key=lambda r: r.iteration)

    return {
        "schema_version": history.schema_version,
        "article_id": history.article_id,
        "updated_at": history.updated_at,
        "rounds": [_compact_critic_round(r) for r in kept_rounds],
    }


@dataclass
class MemoryCompactResult:
    ok: bool
    memory_dir: str
    dry_run: bool
    compacted_projects: int
    compacted_files: int
    bytes_before: int
    bytes_after: int
    bytes_saved: int
    already_clean: bool
    compacted_article_ids: List[str] = field(default_factory=list)
    protected_article_ids: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def compact_memory(
    memory_dir: Optional[Path] = None,
    *,
    exclude_article_ids: Optional[Sequence[str]] = None,
    keep_latest: bool = True,
    dry_run: bool = False,
) -> MemoryCompactResult:
    """Deterministically compact older project memory files in place, protecting current work.

    Protected projects (never modified):
    - Every article ID in `exclude_article_ids`
    - Active session `article_id` from `.newsroom_session.json` (when `active` is true)
    - Most recently modified project in `memory_dir` when `keep_latest=True`
    """
    base_dir = resolve_memory_dir(memory_dir)
    warnings: List[str] = []

    protected: Set[str] = set()
    if exclude_article_ids:
        for raw_id in exclude_article_ids:
            cleaned = str(raw_id or "").strip()
            if not cleaned:
                continue
            _validate_article_id_format(cleaned)
            protected.add(cleaned)

    if not base_dir.exists() or not base_dir.is_dir():
        return MemoryCompactResult(
            ok=True,
            memory_dir=str(base_dir),
            dry_run=bool(dry_run),
            compacted_projects=0,
            compacted_files=0,
            bytes_before=0,
            bytes_after=0,
            bytes_saved=0,
            already_clean=True,
            compacted_article_ids=[],
            protected_article_ids=sorted(protected),
            warnings=warnings,
        )

    base_resolved = base_dir.resolve()
    session_article = _read_active_session_article_id(base_dir, base_resolved, warnings)
    if session_article:
        protected.add(session_article)

    # Discover all project files grouped by article_id
    project_files: Dict[str, Dict[str, Path]] = {}
    project_max_mtime_ns: Dict[str, int] = {}

    for suffix, key in ((".cuts.json", "cuts"), (".critic.json", "critic")):
        for path in sorted(base_dir.glob(f"*{suffix}")):
            article_id = path.name[: -len(suffix)]
            if not ARTICLE_ID_RE.match(article_id):
                warnings.append(f"Skipped invalid article filename '{path.name}'.")
                continue
            if path.is_symlink():
                warnings.append(f"Skipped symlinked memory file '{path.name}'.")
                continue
            if not _is_safe_memory_file(path, base_resolved):
                warnings.append(f"Skipped unsafe memory file '{path.name}'.")
                continue
            try:
                st = path.lstat()
            except OSError as exc:
                warnings.append(f"Could not stat '{path.name}': {exc}")
                continue
            if not stat.S_ISREG(st.st_mode):
                warnings.append(f"Skipped non-regular memory file '{path.name}'.")
                continue
            project_files.setdefault(article_id, {})[key] = path
            if _is_valid_json_object_file(path):
                prev_mtime = project_max_mtime_ns.get(article_id, -1)
                if st.st_mtime_ns > prev_mtime:
                    project_max_mtime_ns[article_id] = st.st_mtime_ns

    if keep_latest and project_max_mtime_ns:
        latest_id = max(project_max_mtime_ns.items(), key=lambda kv: (kv[1], kv[0]))[0]
        protected.add(latest_id)

    compacted_ids: List[str] = []
    compacted_files = 0
    total_before = 0
    total_after = 0

    for article_id in sorted(project_files.keys()):
        if article_id in protected:
            continue
        files = project_files[article_id]
        project_changed = False

        cuts_path = files.get("cuts")
        if cuts_path is not None:
            if not _is_safe_memory_file(cuts_path, base_resolved):
                warnings.append(f"Skipped unsafe ledger '{cuts_path.name}'.")
            else:
                try:
                    orig_stat = cuts_path.lstat()
                    orig_size = orig_stat.st_size
                    ledger = load_ledger(article_id, memory_dir=base_dir)
                    compacted_payload = _compact_ledger_dict(ledger)
                    serialized = json.dumps(compacted_payload, separators=(",", ":"), ensure_ascii=False) + "\n"
                    new_size = len(serialized.encode("utf-8"))
                    total_before += orig_size
                    if new_size < orig_size:
                        if not dry_run:
                            if not _is_safe_memory_file(cuts_path, base_resolved):
                                warnings.append(f"Skipped unsafe ledger '{cuts_path.name}'.")
                                total_after += orig_size
                                continue
                            _atomic_write_compact_json(
                                cuts_path,
                                serialized,
                                preserve_atime_ns=orig_stat.st_atime_ns,
                                preserve_mtime_ns=orig_stat.st_mtime_ns,
                            )
                        total_after += new_size
                        compacted_files += 1
                        project_changed = True
                    else:
                        total_after += orig_size
                except (CutValidationError, OSError, UnicodeDecodeError) as exc:
                    warnings.append(f"Skipped ledger '{cuts_path.name}': {exc}")

        critic_path = files.get("critic")
        if critic_path is not None:
            if not _is_safe_memory_file(critic_path, base_resolved):
                warnings.append(f"Skipped unsafe critic history '{critic_path.name}'.")
            else:
                try:
                    orig_stat = critic_path.lstat()
                    orig_size = orig_stat.st_size
                    history = load_critic_history(article_id, memory_dir=base_dir)
                    compacted_payload = _compact_critic_history_dict(history)
                    serialized = json.dumps(compacted_payload, separators=(",", ":"), ensure_ascii=False) + "\n"
                    new_size = len(serialized.encode("utf-8"))
                    total_before += orig_size
                    if new_size < orig_size:
                        if not dry_run:
                            if not _is_safe_memory_file(critic_path, base_resolved):
                                warnings.append(f"Skipped unsafe critic history '{critic_path.name}'.")
                                total_after += orig_size
                                continue
                            _atomic_write_compact_json(
                                critic_path,
                                serialized,
                                preserve_atime_ns=orig_stat.st_atime_ns,
                                preserve_mtime_ns=orig_stat.st_mtime_ns,
                            )
                        total_after += new_size
                        compacted_files += 1
                        project_changed = True
                    else:
                        total_after += orig_size
                except (CriticError, OSError, UnicodeDecodeError) as exc:
                    warnings.append(f"Skipped critic history '{critic_path.name}': {exc}")

        if project_changed:
            compacted_ids.append(article_id)

    bytes_saved = max(0, total_before - total_after)
    return MemoryCompactResult(
        ok=True,
        memory_dir=str(base_dir),
        dry_run=bool(dry_run),
        compacted_projects=len(compacted_ids),
        compacted_files=compacted_files,
        bytes_before=total_before,
        bytes_after=total_after,
        bytes_saved=bytes_saved,
        already_clean=(len(compacted_ids) == 0),
        compacted_article_ids=compacted_ids,
        protected_article_ids=sorted(protected),
        warnings=warnings,
    )
