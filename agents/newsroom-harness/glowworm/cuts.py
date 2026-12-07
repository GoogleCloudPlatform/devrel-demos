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
"""Lifted Evidence Cuts Memory Box for Glowworm V2.

Zero-dependency Python stdlib ledger implementing:
- Per-article JSON sideband storage (`memory/<article-id>.cuts.json`)
- Verbatim source auto-anchoring & paragraph SHA-256 revision transport
- Belnap 4-state + Situated Memory authority evaluation
- Sweldens lifting-scheme VoiceProfile reconstruction
- Size-capped standing Core slice & fast machine-first retrieval
"""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field, fields as dataclass_fields, replace as dataclass_replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple, get_type_hints

from .profiles import VoiceProfile, resolve_voice_profile


SCHEMA_VERSION = "1.0"
ARTICLE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
AUTHORITY_RANK: Dict[str, int] = {
    "publisher_policy": 3,
    "author_directive": 2,
    "reviewer_suggestion": 1,
}
LEAF_KINDS: Tuple[str, ...] = ("delta", "evidence", "quote", "rule", "prohibition", "voice_anchor")
GUARD_KINDS: Tuple[str, ...] = ("supersedes", "opposes", "resolves_conflict")
SOURCE_ROLES: Tuple[str, ...] = ("root_draft", "reference", "research_notes")
DEFAULT_CORE_MAX_ITEMS = 12
DEFAULT_CORE_MAX_CHARS = 2400

_NON_TUNABLE_VOICE_FIELDS: Set[str] = {"name", "executive_weight", "technical_weight"}
_VOICE_TYPE_HINTS = get_type_hints(VoiceProfile)
TUNABLE_VOICE_FIELDS: Dict[str, type] = {
    f.name: _VOICE_TYPE_HINTS[f.name]
    for f in dataclass_fields(VoiceProfile)
    if f.name not in _NON_TUNABLE_VOICE_FIELDS
}
_ADDITIVE_DELTA_FIELDS: Set[str] = {"banned_terms", "required_terms"}
_BLANK_LINE_SEP_RE = re.compile(r"\n[ \t]*\n+")

_REPO_ROOT = Path(__file__).resolve().parent.parent


class CutValidationError(Exception):
    """Structured domain or validation error raised by the Memory Box."""

    def __init__(
        self,
        code: str,
        message: str,
        details: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details: List[Dict[str, Any]] = list(details) if details else []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": False,
            "error_code": self.code,
            "message": self.message,
            "details": self.details,
        }


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 Z format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class BaseVoiceConfig:
    voice: str = "executive"
    executive_weight: Optional[float] = None
    technical_weight: Optional[float] = None
    mix: Optional[Dict[str, str]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "voice": self.voice,
            "executive_weight": self.executive_weight,
            "technical_weight": self.technical_weight,
            "mix": dict(self.mix) if self.mix is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BaseVoiceConfig":
        if not isinstance(data, dict):
            raise CutValidationError("CORRUPT_LEDGER", "base_voice must be a JSON object.")
        mix_raw = data.get("mix")
        if mix_raw is not None and not isinstance(mix_raw, dict):
            raise CutValidationError("CORRUPT_LEDGER", "base_voice.mix must be a JSON object or null.")
        return cls(
            voice=str(data.get("voice", "executive")),
            executive_weight=data.get("executive_weight"),
            technical_weight=data.get("technical_weight"),
            mix={str(k): str(v) for k, v in mix_raw.items()} if mix_raw is not None else None,
        )


@dataclass
class CoreCap:
    max_items: int = DEFAULT_CORE_MAX_ITEMS
    max_chars: int = DEFAULT_CORE_MAX_CHARS

    def __post_init__(self) -> None:
        if isinstance(self.max_items, bool) or not isinstance(self.max_items, int) or self.max_items < 1:
            raise CutValidationError("INVALID_PAYLOAD", "core_cap.max_items must be an integer >= 1.")
        if isinstance(self.max_chars, bool) or not isinstance(self.max_chars, int) or self.max_chars < 1:
            raise CutValidationError("INVALID_PAYLOAD", "core_cap.max_chars must be an integer >= 1.")

    def to_dict(self) -> Dict[str, int]:
        return {"max_items": self.max_items, "max_chars": self.max_chars}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CoreCap":
        if not isinstance(data, dict):
            raise CutValidationError("CORRUPT_LEDGER", "core_cap must be a JSON object.")
        return cls(
            max_items=data.get("max_items", DEFAULT_CORE_MAX_ITEMS),
            max_chars=data.get("max_chars", DEFAULT_CORE_MAX_CHARS),
        )


@dataclass
class ParagraphChunk:
    index: int
    sha256: str
    start_char: int
    end_char: int
    text: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "sha256": self.sha256,
            "start_char": self.start_char,
            "end_char": self.end_char,
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ParagraphChunk":
        if not isinstance(data, dict):
            raise CutValidationError("CORRUPT_LEDGER", "paragraph entry must be a JSON object.")
        try:
            return cls(
                index=int(data["index"]),
                sha256=str(data["sha256"]),
                start_char=int(data["start_char"]),
                end_char=int(data["end_char"]),
                text=str(data["text"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CutValidationError("CORRUPT_LEDGER", f"Invalid paragraph entry: {exc}") from exc


@dataclass
class SourceSnapshot:
    uri: str
    revision: int
    doc_sha256: str
    ingested_at: str
    paragraphs: List[ParagraphChunk] = field(default_factory=list)
    role: str = "reference"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "uri": self.uri,
            "role": self.role,
            "revision": self.revision,
            "doc_sha256": self.doc_sha256,
            "ingested_at": self.ingested_at,
            "paragraphs": [p.to_dict() for p in self.paragraphs],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SourceSnapshot":
        if not isinstance(data, dict):
            raise CutValidationError("CORRUPT_LEDGER", "source snapshot must be a JSON object.")
        try:
            raw_paras = data.get("paragraphs", [])
            if not isinstance(raw_paras, list):
                raise TypeError("paragraphs must be a list")
            role = str(data.get("role", "reference"))
            if role not in SOURCE_ROLES:
                raise CutValidationError("CORRUPT_LEDGER", f"Invalid source role '{role}'. Expected one of {SOURCE_ROLES}.")
            return cls(
                uri=str(data["uri"]),
                revision=int(data["revision"]),
                doc_sha256=str(data["doc_sha256"]),
                ingested_at=str(data["ingested_at"]),
                paragraphs=[ParagraphChunk.from_dict(p) for p in raw_paras],
                role=role,
            )
        except CutValidationError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise CutValidationError("CORRUPT_LEDGER", f"Invalid source snapshot: {exc}") from exc


@dataclass
class LeafSource:
    uri: Optional[str] = None
    revision: Optional[int] = None
    paragraph_hashes: List[str] = field(default_factory=list)
    char_span: Optional[List[int]] = None
    excerpt_sha256: Optional[str] = None
    excerpt: Optional[str] = None
    comment_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "uri": self.uri,
            "revision": self.revision,
            "paragraph_hashes": list(self.paragraph_hashes),
            "char_span": list(self.char_span) if self.char_span is not None else None,
            "excerpt_sha256": self.excerpt_sha256,
            "excerpt": self.excerpt,
            "comment_id": self.comment_id,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LeafSource":
        if not isinstance(data, dict):
            raise CutValidationError("CORRUPT_LEDGER", "leaf.source must be a JSON object.")
        span = data.get("char_span")
        if span is not None:
            if not isinstance(span, list) or len(span) != 2:
                raise CutValidationError("CORRUPT_LEDGER", "leaf.source.char_span must be [start, end] or null.")
            span = [int(span[0]), int(span[1])]
        ph = data.get("paragraph_hashes", [])
        if not isinstance(ph, list):
            raise CutValidationError("CORRUPT_LEDGER", "leaf.source.paragraph_hashes must be a list.")
        rev = data.get("revision")
        return cls(
            uri=str(data["uri"]) if data.get("uri") is not None else None,
            revision=int(rev) if rev is not None else None,
            paragraph_hashes=[str(x) for x in ph],
            char_span=span,
            excerpt_sha256=str(data["excerpt_sha256"]) if data.get("excerpt_sha256") is not None else None,
            excerpt=str(data["excerpt"]) if data.get("excerpt") is not None else None,
            comment_id=str(data["comment_id"]) if data.get("comment_id") is not None else None,
        )


@dataclass
class CutLeaf:
    id: str
    kind: str
    authority: str
    payload: Dict[str, Any]
    speaker: Optional[str] = None
    topic_key: Optional[str] = None
    polarity: Dict[str, int] = field(default_factory=lambda: {"p": 1, "n": 0})
    core: bool = False
    source: LeafSource = field(default_factory=LeafSource)
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "authority": self.authority,
            "speaker": self.speaker,
            "topic_key": self.topic_key,
            "polarity": {"p": int(self.polarity.get("p", 1)), "n": int(self.polarity.get("n", 0))},
            "core": bool(self.core),
            "source": self.source.to_dict(),
            "payload": dict(self.payload),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CutLeaf":
        if not isinstance(data, dict):
            raise CutValidationError("CORRUPT_LEDGER", "leaf entry must be a JSON object.")
        try:
            pol = data.get("polarity", {"p": 1, "n": 0})
            if not isinstance(pol, dict):
                raise TypeError("polarity must be a dict")
            payload = data["payload"]
            if not isinstance(payload, dict):
                raise TypeError("payload must be a dict")
            kind = str(data["kind"])
            authority = str(data["authority"])
            if kind not in LEAF_KINDS:
                raise CutValidationError("CORRUPT_LEDGER", f"Invalid leaf kind '{kind}'.")
            if authority not in AUTHORITY_RANK:
                raise CutValidationError("CORRUPT_LEDGER", f"Invalid leaf authority '{authority}'.")
            return cls(
                id=str(data["id"]),
                kind=kind,
                authority=authority,
                speaker=str(data["speaker"]) if data.get("speaker") is not None else None,
                topic_key=str(data["topic_key"]) if data.get("topic_key") is not None else None,
                polarity={"p": int(pol.get("p", 1)), "n": int(pol.get("n", 0))},
                core=bool(data.get("core", False)),
                source=LeafSource.from_dict(data.get("source", {})),
                payload=dict(payload),
                created_at=str(data["created_at"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise CutValidationError("CORRUPT_LEDGER", f"Invalid leaf entry: {exc}") from exc


@dataclass
class DefeaterGuard:
    id: str
    kind: str
    target_id: str
    authority: str
    reason: str
    defeater_id: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "target_id": self.target_id,
            "defeater_id": self.defeater_id,
            "authority": self.authority,
            "reason": self.reason,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DefeaterGuard":
        if not isinstance(data, dict):
            raise CutValidationError("CORRUPT_LEDGER", "guard entry must be a JSON object.")
        try:
            kind = str(data["kind"])
            authority = str(data["authority"])
            if kind not in GUARD_KINDS:
                raise CutValidationError("CORRUPT_LEDGER", f"Invalid guard kind '{kind}'.")
            if authority not in AUTHORITY_RANK:
                raise CutValidationError("CORRUPT_LEDGER", f"Invalid guard authority '{authority}'.")
            return cls(
                id=str(data["id"]),
                kind=kind,
                target_id=str(data["target_id"]),
                defeater_id=str(data["defeater_id"]) if data.get("defeater_id") is not None else None,
                authority=authority,
                reason=str(data["reason"]),
                created_at=str(data["created_at"]),
            )
        except CutValidationError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise CutValidationError("CORRUPT_LEDGER", f"Invalid guard entry: {exc}") from exc


@dataclass
class CutLedger:
    article_id: str
    schema_version: str = SCHEMA_VERSION
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    base_voice: BaseVoiceConfig = field(default_factory=BaseVoiceConfig)
    core_cap: CoreCap = field(default_factory=CoreCap)
    sources: Dict[str, SourceSnapshot] = field(default_factory=dict)
    leaves: List[CutLeaf] = field(default_factory=list)
    guards: List[DefeaterGuard] = field(default_factory=list)

    @classmethod
    def new(
        cls,
        article_id: str,
        *,
        base_voice: Optional[BaseVoiceConfig] = None,
        core_cap: Optional[CoreCap] = None,
    ) -> "CutLedger":
        _validate_article_id_format(article_id)
        now = utc_now_iso()
        return cls(
            article_id=article_id,
            schema_version=SCHEMA_VERSION,
            created_at=now,
            updated_at=now,
            base_voice=base_voice if base_voice is not None else BaseVoiceConfig(),
            core_cap=core_cap if core_cap is not None else CoreCap(),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "article_id": self.article_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "base_voice": self.base_voice.to_dict(),
            "core_cap": self.core_cap.to_dict(),
            "sources": {uri: snap.to_dict() for uri, snap in self.sources.items()},
            "leaves": [leaf.to_dict() for leaf in self.leaves],
            "guards": [guard.to_dict() for guard in self.guards],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CutLedger":
        if not isinstance(data, dict):
            raise CutValidationError("CORRUPT_LEDGER", "Ledger root must be a JSON object.")
        if "schema_version" not in data:
            raise CutValidationError("CORRUPT_LEDGER", "Missing required field 'schema_version'.")
        ver = str(data["schema_version"])
        if ver != SCHEMA_VERSION:
            raise CutValidationError(
                "UNSUPPORTED_SCHEMA_VERSION",
                f"Unsupported ledger schema_version '{ver}' (expected '{SCHEMA_VERSION}').",
            )
        try:
            article_id = str(data["article_id"])
            _validate_article_id_format(article_id)
            sources_raw = data.get("sources", {})
            leaves_raw = data.get("leaves", [])
            guards_raw = data.get("guards", [])
            if not isinstance(sources_raw, dict) or not isinstance(leaves_raw, list) or not isinstance(guards_raw, list):
                raise TypeError("sources must be an object; leaves and guards must be lists.")
            return cls(
                schema_version=ver,
                article_id=article_id,
                created_at=str(data["created_at"]),
                updated_at=str(data["updated_at"]),
                base_voice=BaseVoiceConfig.from_dict(data.get("base_voice", {})),
                core_cap=CoreCap.from_dict(data.get("core_cap", {})),
                sources={str(uri): SourceSnapshot.from_dict(snap) for uri, snap in sources_raw.items()},
                leaves=[CutLeaf.from_dict(leaf) for leaf in leaves_raw],
                guards=[DefeaterGuard.from_dict(guard) for guard in guards_raw],
            )
        except CutValidationError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise CutValidationError("CORRUPT_LEDGER", f"Malformed ledger fields: {exc}") from exc


def _validate_article_id_format(article_id: str) -> None:
    if not isinstance(article_id, str) or not ARTICLE_ID_RE.match(article_id):
        raise CutValidationError(
            "INVALID_ARTICLE_ID",
            f"Invalid article_id '{article_id}'. Must match {ARTICLE_ID_RE.pattern}.",
        )


def resolve_memory_dir(memory_dir: Optional[Path] = None) -> Path:
    """Resolve ledger storage directory: explicit arg -> GLOWWORM_MEMORY_DIR -> <repo>/memory."""
    if memory_dir is not None:
        return Path(memory_dir)
    env_dir = os.environ.get("GLOWWORM_MEMORY_DIR")
    if env_dir:
        return Path(env_dir)
    return _REPO_ROOT / "memory"


def resolve_ledger_path(article_id: str, memory_dir: Optional[Path] = None) -> Path:
    """Validate article_id slug and verify path containment (blocking path traversal and symlink escapes)."""
    _validate_article_id_format(article_id)
    base_dir = resolve_memory_dir(memory_dir)
    base_resolved = base_dir.resolve()
    target = base_dir / f"{article_id}.cuts.json"
    target_resolved = target.resolve()
    if not target_resolved.is_relative_to(base_resolved) or target_resolved == base_resolved:
        raise CutValidationError(
            "INVALID_ARTICLE_ID",
            f"Resolved ledger path escapes memory directory for article_id '{article_id}'.",
        )
    return target


def save_ledger(ledger: CutLedger, memory_dir: Optional[Path] = None) -> Path:
    """Atomically persist ledger to disk via sibling temp file + fsync + os.replace."""
    target = resolve_ledger_path(ledger.article_id, memory_dir=memory_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Re-check containment after directory creation in case of pre-existing symlinks
    resolve_ledger_path(ledger.article_id, memory_dir=memory_dir)

    ledger.updated_at = utc_now_iso()
    serialized = json.dumps(ledger.to_dict(), indent=2, ensure_ascii=False) + "\n"

    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{ledger.article_id}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return target


def slugify_article_id(raw_title: Optional[str], *, fallback: str = "article", max_len: int = 48) -> str:
    """Convert an arbitrary document title into a valid lowercase Glowworm article_id slug."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", str(raw_title or "").strip().lower()).strip("-")
    if not cleaned:
        cleaned = re.sub(r"[^a-z0-9]+", "-", str(fallback or "article").strip().lower()).strip("-") or "article"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("-") or cleaned[:1]
    if not ARTICLE_ID_RE.match(cleaned):
        cleaned = "article"
    return cleaned


def _make_unique_article_id(article_id: str, *, memory_dir: Optional[Path] = None) -> str:
    """Return article_id if unused, else append -YYYYMMDD (and -2, -3, ...) staying within 64 chars."""
    if not resolve_ledger_path(article_id, memory_dir=memory_dir).exists():
        return article_id
    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")

    def _fit(base: str, suffix: str) -> str:
        max_base = max(1, 64 - len(suffix))
        trimmed = base[:max_base].rstrip("._-") or base[:1]
        return f"{trimmed}{suffix}"

    cand = _fit(article_id, f"-{date_tag}")
    if not resolve_ledger_path(cand, memory_dir=memory_dir).exists():
        return cand
    counter = 2
    while True:
        cand = _fit(article_id, f"-{date_tag}-{counter}")
        if not resolve_ledger_path(cand, memory_dir=memory_dir).exists():
            return cand
        counter += 1


def init_ledger(
    article_id: str,
    *,
    base_voice: Optional[BaseVoiceConfig] = None,
    core_cap: Optional[CoreCap] = None,
    memory_dir: Optional[Path] = None,
    force: bool = False,
    unique: bool = False,
) -> Tuple[CutLedger, Path]:
    """Create and persist a new article ledger; fail if already present unless force=True or unique=True."""
    if force and unique:
        raise CutValidationError("INVALID_PAYLOAD", "Cannot combine force=True and unique=True.")
    resolved_id = _make_unique_article_id(article_id, memory_dir=memory_dir) if unique else article_id
    target = resolve_ledger_path(resolved_id, memory_dir=memory_dir)
    if target.exists() and not force:
        raise CutValidationError(
            "LEDGER_EXISTS",
            f"Ledger already exists for '{resolved_id}' at {target}. Use --unique to auto-suffix or --force to overwrite.",
        )
    ledger = CutLedger.new(resolved_id, base_voice=base_voice, core_cap=core_cap)
    saved_path = save_ledger(ledger, memory_dir=memory_dir)
    return ledger, saved_path


def load_ledger(article_id: str, memory_dir: Optional[Path] = None) -> CutLedger:
    """Load and validate an existing article ledger from disk."""
    target = resolve_ledger_path(article_id, memory_dir=memory_dir)
    if not target.exists():
        raise CutValidationError("LEDGER_NOT_FOUND", f"Ledger not found for '{article_id}' at {target}.")
    try:
        raw_text = target.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, json.JSONDecodeError) as exc:
        raise CutValidationError("CORRUPT_LEDGER", f"Failed to read/parse ledger '{article_id}': {exc}") from exc
    return CutLedger.from_dict(data)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _next_sequential_id(existing_ids: Set[str], prefix: str) -> str:
    n = len(existing_ids) + 1
    while f"{prefix}_{n:04d}" in existing_ids:
        n += 1
    return f"{prefix}_{n:04d}"


def chunk_source_text(text: str) -> Tuple[str, str, List[ParagraphChunk]]:
    """Normalize newlines and split text into non-empty paragraphs with exact Unicode codepoint spans."""
    norm = _normalize_newlines(text)
    doc_sha = _sha256_text(norm)
    chunks: List[ParagraphChunk] = []
    pos = 0
    length = len(norm)
    idx = 0

    while pos < length:
        sep_match = _BLANK_LINE_SEP_RE.search(norm, pos)
        raw_end = sep_match.start() if sep_match else length
        seg = norm[pos:raw_end]
        # Trim leading/trailing blank lines or whitespace-only outer lines while preserving exact offsets
        lstrip_len = len(seg) - len(seg.lstrip("\n"))
        rstrip_len = len(seg) - len(seg.rstrip("\n"))
        start_c = pos + lstrip_len
        end_c = raw_end - rstrip_len
        block = norm[start_c:end_c]
        if block.strip():
            chunks.append(
                ParagraphChunk(
                    index=idx,
                    sha256=_sha256_text(block),
                    start_char=start_c,
                    end_char=end_c,
                    text=block,
                )
            )
            idx += 1
        if sep_match:
            pos = sep_match.end()
        else:
            break

    return norm, doc_sha, chunks


def _reconstruct_source_buffer(snapshot: SourceSnapshot) -> str:
    """Reconstruct normalized source text placing every paragraph at its exact [start_char:end_char]."""
    if not snapshot.paragraphs:
        return ""
    parts: List[str] = []
    cursor = 0
    for p in snapshot.paragraphs:
        if p.start_char > cursor:
            parts.append("\n" * (p.start_char - cursor))
        parts.append(p.text)
        cursor = p.end_char
    return "".join(parts)


def ingest_source(ledger: CutLedger, uri: str, text: str, *, role: str = "reference") -> SourceSnapshot:
    """Ingest revision 1 of a source document into the ledger."""
    if not isinstance(uri, str) or not uri.strip():
        raise CutValidationError("INVALID_PAYLOAD", "source uri must be a non-empty string.")
    if not isinstance(role, str) or role not in SOURCE_ROLES:
        raise CutValidationError("INVALID_PAYLOAD", f"Invalid source role '{role}'. Expected one of {SOURCE_ROLES}.")
    uri = uri.strip()
    if uri in ledger.sources:
        raise CutValidationError(
            "SOURCE_ALREADY_EXISTS",
            f"Source '{uri}' is already ingested (revision {ledger.sources[uri].revision}). "
            "Use 'glowworm cuts transport' to update it to the next revision.",
        )
    _, doc_sha, paragraphs = chunk_source_text(text)
    snapshot = SourceSnapshot(
        uri=uri,
        revision=1,
        doc_sha256=doc_sha,
        ingested_at=utc_now_iso(),
        paragraphs=paragraphs,
        role=role,
    )
    ledger.sources[uri] = snapshot
    return snapshot


def _find_nth_substring(haystack: str, needle: str, occurrence: int) -> Optional[Tuple[int, int]]:
    start = 0
    for _ in range(occurrence):
        pos = haystack.find(needle, start)
        if pos == -1:
            return None
        start = pos + 1
    found = start - 1
    return found, found + len(needle)


_EXCERPT_TYPOGRAPHY_MAP = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u201f": '"',
        "\u00a0": " ",
        "\u202f": " ",
    }
)


def _collapse_whitespace_with_map(text: str) -> Tuple[str, List[Tuple[int, int]]]:
    """Collapse whitespace & normalize smart quotes 1-to-1 while mapping each output char to (orig_start, orig_end)."""
    translated = text.translate(_EXCERPT_TYPOGRAPHY_MAP)
    out_chars: List[str] = []
    spans: List[Tuple[int, int]] = []
    i = 0
    n = len(translated)
    while i < n:
        if translated[i].isspace():
            ws_start = i
            while i < n and translated[i].isspace():
                i += 1
            if out_chars and out_chars[-1] != " ":
                out_chars.append(" ")
                spans.append((ws_start, i))
        else:
            out_chars.append(translated[i])
            spans.append((i, i + 1))
            i += 1
    if out_chars and out_chars[-1] == " ":
        out_chars.pop()
        spans.pop()
    return "".join(out_chars), spans


def anchor_excerpt(
    snapshot: SourceSnapshot,
    excerpt: str,
    occurrence: int = 1,
) -> Tuple[List[int], str, List[str], str]:
    """Locate excerpt verbatim in snapshot (exact match, then whitespace-collapsed fallback preserving codepoint offsets)."""
    if not isinstance(excerpt, str) or not excerpt.strip():
        raise CutValidationError("INVALID_PAYLOAD", "excerpt must be a non-empty string.")
    if isinstance(occurrence, bool) or not isinstance(occurrence, int) or occurrence < 1:
        raise CutValidationError("INVALID_PAYLOAD", "occurrence must be an integer >= 1.")

    source_text = _reconstruct_source_buffer(snapshot)
    norm_excerpt = _normalize_newlines(excerpt)

    span = _find_nth_substring(source_text, norm_excerpt, occurrence)
    if span is None:
        collapsed_src, orig_spans = _collapse_whitespace_with_map(source_text)
        collapsed_needle, _ = _collapse_whitespace_with_map(norm_excerpt)
        if collapsed_needle:
            c_span = _find_nth_substring(collapsed_src, collapsed_needle, occurrence)
            if c_span is not None:
                c_start, c_end = c_span
                orig_start = orig_spans[c_start][0]
                orig_end = orig_spans[c_end - 1][1]
                span = (orig_start, orig_end)

    if span is None:
        raise CutValidationError(
            "EXCERPT_NOT_FOUND",
            f"Excerpt was not found verbatim in source '{snapshot.uri}' (revision {snapshot.revision}, occurrence {occurrence}).",
        )

    start_c, end_c = span
    matched_text = source_text[start_c:end_c]
    p_hashes = [
        p.sha256
        for p in snapshot.paragraphs
        if p.start_char < end_c and p.end_char > start_c
    ]
    return [start_c, end_c], _sha256_text(matched_text), p_hashes, matched_text


def _validate_str_list(val: Any, field_name: str, *, allow_empty: bool = True) -> List[str]:
    if val is None:
        if allow_empty:
            return []
        raise CutValidationError("INVALID_PAYLOAD", f"'{field_name}' must be a non-empty list of strings.")
    if not isinstance(val, list) or any(not isinstance(x, str) or not x.strip() for x in val):
        raise CutValidationError("INVALID_PAYLOAD", f"'{field_name}' must be a list of non-empty strings.")
    if not allow_empty and not val:
        raise CutValidationError("INVALID_PAYLOAD", f"'{field_name}' must be a non-empty list of strings.")
    return [x.strip() for x in val]


def validate_leaf_payload(kind: str, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """Validate typed payload by leaf kind and return (normalized_payload, auto_topic_key)."""
    if kind not in LEAF_KINDS:
        raise CutValidationError("INVALID_PAYLOAD", f"Unsupported cut kind '{kind}'. Expected one of {LEAF_KINDS}.")
    if not isinstance(payload, dict):
        raise CutValidationError("INVALID_PAYLOAD", "payload must be a JSON object.")

    if kind == "delta":
        field_name = payload.get("field")
        if not isinstance(field_name, str) or not field_name.strip():
            raise CutValidationError("INVALID_DELTA_FIELD", "delta.field must be a non-empty string.")
        field_name = field_name.strip()
        if "value" not in payload:
            raise CutValidationError("INVALID_PAYLOAD", "delta.value is required.")
        value = payload["value"]

        if field_name in _ADDITIVE_DELTA_FIELDS:
            terms = _validate_str_list(value, f"delta.{field_name}", allow_empty=False)
            return {"field": field_name, "value": terms}, None

        if field_name not in TUNABLE_VOICE_FIELDS:
            raise CutValidationError(
                "INVALID_DELTA_FIELD",
                f"Unknown or non-tunable VoiceProfile delta field '{field_name}'.",
            )
        expected_type = TUNABLE_VOICE_FIELDS[field_name]
        if expected_type is bool:
            if not isinstance(value, bool):
                raise CutValidationError("INVALID_PAYLOAD", f"delta '{field_name}' requires a boolean value.")
            norm_val: Any = value
        elif expected_type is int:
            if isinstance(value, bool) or not isinstance(value, int):
                raise CutValidationError("INVALID_PAYLOAD", f"delta '{field_name}' requires an integer value.")
            norm_val = value
        elif expected_type is float:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise CutValidationError("INVALID_PAYLOAD", f"delta '{field_name}' requires a numeric value.")
            norm_val = float(value)
        else:
            if not isinstance(value, expected_type):
                raise CutValidationError("INVALID_PAYLOAD", f"delta '{field_name}' has invalid value type.")
            norm_val = value
        return {"field": field_name, "value": norm_val}, f"delta:{field_name}"

    if kind == "evidence":
        claim = payload.get("claim")
        if not isinstance(claim, str) or not claim.strip():
            raise CutValidationError("INVALID_PAYLOAD", "evidence.claim must be a non-empty string.")
        metric = payload.get("metric")
        if isinstance(metric, str) and not metric.strip():
            metric = None
        if metric is not None and not isinstance(metric, str):
            raise CutValidationError("INVALID_PAYLOAD", "evidence.metric must be a non-empty string or null.")
        qualifier = payload.get("qualifier", "")
        if qualifier is None:
            qualifier = ""
        if not isinstance(qualifier, str):
            raise CutValidationError("INVALID_PAYLOAD", "evidence.qualifier must be a string.")
        if metric is not None and not qualifier.strip():
            raise CutValidationError(
                "INVALID_PAYLOAD",
                "evidence.qualifier must be non-empty whenever evidence.metric is provided.",
            )
        req_terms = _validate_str_list(payload.get("required_terms", []), "evidence.required_terms", allow_empty=True)
        return (
            {
                "claim": claim.strip(),
                "metric": metric.strip() if metric is not None else None,
                "qualifier": qualifier.strip(),
                "required_terms": req_terms,
            },
            None,
        )

    if kind == "quote":
        quote_text = payload.get("quote")
        speaker = payload.get("speaker")
        if not isinstance(quote_text, str) or not quote_text.strip():
            raise CutValidationError("INVALID_PAYLOAD", "quote.quote must be a non-empty string.")
        if not isinstance(speaker, str) or not speaker.strip():
            raise CutValidationError("INVALID_PAYLOAD", "quote.speaker must be a non-empty string.")
        title = payload.get("title")
        org = payload.get("org")
        if title is not None and not isinstance(title, str):
            raise CutValidationError("INVALID_PAYLOAD", "quote.title must be a string or null.")
        if org is not None and not isinstance(org, str):
            raise CutValidationError("INVALID_PAYLOAD", "quote.org must be a string or null.")
        return (
            {
                "quote": quote_text.strip(),
                "speaker": speaker.strip(),
                "title": title.strip() if isinstance(title, str) and title.strip() else None,
                "org": org.strip() if isinstance(org, str) and org.strip() else None,
            },
            None,
        )

    if kind == "rule":
        instruction = payload.get("instruction")
        if not isinstance(instruction, str) or not instruction.strip():
            raise CutValidationError("INVALID_PAYLOAD", "rule.instruction must be a non-empty string.")
        scope = payload.get("scope")
        if scope is not None and not isinstance(scope, str):
            raise CutValidationError("INVALID_PAYLOAD", "rule.scope must be a string or null.")
        must_include = _validate_str_list(payload.get("must_include", []), "rule.must_include", allow_empty=True)
        must_avoid = _validate_str_list(payload.get("must_avoid", []), "rule.must_avoid", allow_empty=True)
        return (
            {
                "instruction": instruction.strip(),
                "scope": scope.strip() if isinstance(scope, str) and scope.strip() else None,
                "must_include": must_include,
                "must_avoid": must_avoid,
            },
            None,
        )

    if kind == "voice_anchor":
        anchor_text = payload.get("text")
        if not isinstance(anchor_text, str) or not anchor_text.strip():
            raise CutValidationError("INVALID_PAYLOAD", "voice_anchor.text must be a non-empty string.")
        why = payload.get("why")
        if why is not None and not isinstance(why, str):
            raise CutValidationError("INVALID_PAYLOAD", "voice_anchor.why must be a string or null.")
        preserve_terms = _validate_str_list(
            payload.get("preserve_terms", []), "voice_anchor.preserve_terms", allow_empty=True
        )
        return (
            {
                "text": anchor_text.strip(),
                "why": why.strip() if isinstance(why, str) and why.strip() else None,
                "preserve_terms": preserve_terms,
            },
            None,
        )

    # kind == "prohibition"
    claim_or_entity = payload.get("claim_or_entity")
    reason = payload.get("reason")
    if not isinstance(claim_or_entity, str) or not claim_or_entity.strip():
        raise CutValidationError("INVALID_PAYLOAD", "prohibition.claim_or_entity must be a non-empty string.")
    if not isinstance(reason, str) or not reason.strip():
        raise CutValidationError("INVALID_PAYLOAD", "prohibition.reason must be a non-empty string.")
    forbidden_terms = _validate_str_list(
        payload.get("forbidden_terms", []), "prohibition.forbidden_terms", allow_empty=True
    )
    return (
        {
            "claim_or_entity": claim_or_entity.strip(),
            "reason": reason.strip(),
            "forbidden_terms": forbidden_terms,
        },
        None,
    )


def _validate_authority(authority: str) -> str:
    if not isinstance(authority, str) or authority not in AUTHORITY_RANK:
        raise CutValidationError(
            "INVALID_AUTHORITY",
            f"Invalid authority '{authority}'. Expected one of {tuple(AUTHORITY_RANK.keys())}.",
        )
    return authority


def _creates_guard_cycle(guards: List[DefeaterGuard], defeater_id: str, target_id: str) -> bool:
    """Return True if adding directed edge defeater_id -> target_id creates a cycle."""
    if defeater_id == target_id:
        return True
    adj: Dict[str, List[str]] = {}
    for g in guards:
        if g.kind in ("supersedes", "resolves_conflict") and g.defeater_id:
            adj.setdefault(g.defeater_id, []).append(g.target_id)
    # Check if defeater_id is reachable starting from target_id
    stack = [target_id]
    visited: Set[str] = set()
    while stack:
        node = stack.pop()
        if node == defeater_id:
            return True
        if node in visited:
            continue
        visited.add(node)
        stack.extend(adj.get(node, []))
    return False


def add_guard(
    ledger: CutLedger,
    *,
    kind: str,
    target_id: str,
    authority: str,
    reason: str,
    defeater_id: Optional[str] = None,
) -> DefeaterGuard:
    """Validate and append an explicit defeater/conflict-resolution guard."""
    if kind not in GUARD_KINDS:
        raise CutValidationError("INVALID_PAYLOAD", f"Invalid guard kind '{kind}'. Expected one of {GUARD_KINDS}.")
    _validate_authority(authority)
    if not isinstance(reason, str) or not reason.strip():
        raise CutValidationError("INVALID_PAYLOAD", "guard reason must be a non-empty string.")

    leaf_ids = {leaf.id for leaf in ledger.leaves}
    if not isinstance(target_id, str) or not target_id.strip():
        raise CutValidationError("INVALID_PAYLOAD", "guard target_id must be a non-empty string.")
    if target_id not in leaf_ids:
        raise CutValidationError("UNKNOWN_LEAF_ID", f"Guard target_id '{target_id}' does not exist in ledger.")

    if kind in ("supersedes", "resolves_conflict") and not defeater_id:
        raise CutValidationError("INVALID_PAYLOAD", f"Guard kind '{kind}' requires defeater_id.")
    if defeater_id is not None:
        if not isinstance(defeater_id, str) or not defeater_id.strip():
            raise CutValidationError("INVALID_PAYLOAD", "guard defeater_id must be a non-empty string or null.")
        if defeater_id not in leaf_ids:
            raise CutValidationError("UNKNOWN_LEAF_ID", f"Guard defeater_id '{defeater_id}' does not exist in ledger.")
        if defeater_id == target_id:
            raise CutValidationError("GUARD_CYCLE", f"Guard cannot target itself ('{target_id}').")
        if kind in ("supersedes", "resolves_conflict") and _creates_guard_cycle(ledger.guards, defeater_id, target_id):
            raise CutValidationError(
                "GUARD_CYCLE",
                f"Adding {kind} guard {defeater_id} -> {target_id} would create a cycle.",
            )

    existing_guard_ids = {g.id for g in ledger.guards}
    guard = DefeaterGuard(
        id=_next_sequential_id(existing_guard_ids, "grd"),
        kind=kind,
        target_id=target_id,
        defeater_id=defeater_id,
        authority=authority,
        reason=reason.strip(),
        created_at=utc_now_iso(),
    )
    ledger.guards.append(guard)
    return guard


def add_cut(
    ledger: CutLedger,
    *,
    kind: str,
    authority: str,
    payload: Dict[str, Any],
    speaker: Optional[str] = None,
    topic_key: Optional[str] = None,
    core: bool = False,
    source_uri: Optional[str] = None,
    excerpt: Optional[str] = None,
    occurrence: int = 1,
    comment_id: Optional[str] = None,
    supersedes: Optional[str] = None,
    supersedes_reason: str = "Superseded by newer cut",
) -> Tuple[CutLeaf, Optional[DefeaterGuard]]:
    """Validate, auto-anchor against ingested sources when applicable, and append a CutLeaf."""
    _validate_authority(authority)
    if not isinstance(core, bool):
        raise CutValidationError("INVALID_PAYLOAD", "core must be a boolean.")
    norm_payload, auto_topic = validate_leaf_payload(kind, payload)
    resolved_topic = auto_topic if auto_topic is not None else (
        topic_key.strip() if isinstance(topic_key, str) and topic_key.strip() else None
    )

    if source_uri is not None and not isinstance(source_uri, str):
        raise CutValidationError("INVALID_PAYLOAD", "source_uri must be a string or null.")
    if comment_id is not None and not isinstance(comment_id, str):
        raise CutValidationError("INVALID_PAYLOAD", "comment_id must be a string or null.")
    if speaker is not None and not isinstance(speaker, str):
        raise CutValidationError("INVALID_PAYLOAD", "speaker must be a string or null.")
    if topic_key is not None and not isinstance(topic_key, str):
        raise CutValidationError("INVALID_PAYLOAD", "topic_key must be a string or null.")

    if supersedes is not None:
        if not isinstance(supersedes, str) or not supersedes.strip():
            raise CutValidationError("INVALID_PAYLOAD", "supersedes must be a non-empty cut ID string or null.")
        supersedes = supersedes.strip()
        if supersedes not in {leaf.id for leaf in ledger.leaves}:
            raise CutValidationError("UNKNOWN_LEAF_ID", f"supersedes target '{supersedes}' does not exist in ledger.")

    if supersedes_reason is not None and not isinstance(supersedes_reason, str):
        raise CutValidationError("INVALID_PAYLOAD", "supersedes_reason must be a string.")
    normalized_supersedes_reason = (
        supersedes_reason.strip()
        if isinstance(supersedes_reason, str) and supersedes_reason.strip()
        else "Superseded by newer cut"
    )

    leaf_source = LeafSource(
        uri=source_uri.strip() if isinstance(source_uri, str) and source_uri.strip() else None,
        comment_id=comment_id.strip() if isinstance(comment_id, str) and comment_id.strip() else None,
    )

    effective_excerpt = excerpt
    if kind == "quote" and effective_excerpt is None and leaf_source.uri and leaf_source.uri in ledger.sources:
        effective_excerpt = norm_payload["quote"]
    elif kind == "voice_anchor" and effective_excerpt is None and leaf_source.uri and leaf_source.uri in ledger.sources:
        effective_excerpt = norm_payload["text"]

    if leaf_source.uri and leaf_source.uri in ledger.sources:
        snapshot = ledger.sources[leaf_source.uri]
        if effective_excerpt is not None:
            char_span, ex_sha, p_hashes, matched_text = anchor_excerpt(
                snapshot, effective_excerpt, occurrence=occurrence
            )
            leaf_source.revision = snapshot.revision
            leaf_source.char_span = char_span
            leaf_source.excerpt_sha256 = ex_sha
            leaf_source.paragraph_hashes = p_hashes
            leaf_source.excerpt = matched_text
        elif kind in ("evidence", "quote"):
            raise CutValidationError(
                "INVALID_PAYLOAD",
                f"'{kind}' cut referencing ingested source '{leaf_source.uri}' must include an excerpt for verbatim anchoring.",
            )
        else:
            leaf_source.revision = snapshot.revision
    elif effective_excerpt is not None:
        leaf_source.excerpt = _normalize_newlines(effective_excerpt)
        leaf_source.excerpt_sha256 = _sha256_text(leaf_source.excerpt)

    existing_ids = {leaf.id for leaf in ledger.leaves}
    leaf = CutLeaf(
        id=_next_sequential_id(existing_ids, "cut"),
        kind=kind,
        authority=authority,
        speaker=speaker.strip() if isinstance(speaker, str) and speaker.strip() else None,
        topic_key=resolved_topic,
        polarity={"p": 1, "n": 0},
        core=core,
        source=leaf_source,
        payload=norm_payload,
        created_at=utc_now_iso(),
    )
    ledger.leaves.append(leaf)

    guard: Optional[DefeaterGuard] = None
    if supersedes is not None:
        try:
            guard = add_guard(
                ledger,
                kind="supersedes",
                target_id=supersedes,
                defeater_id=leaf.id,
                authority=authority,
                reason=normalized_supersedes_reason,
            )
        except Exception:
            ledger.leaves.pop()
            raise
    return leaf, guard


def add_cuts_batch(
    ledger: CutLedger,
    items: Any,
) -> Tuple[List[CutLeaf], List[DefeaterGuard]]:
    """Atomically validate, auto-anchor, and append a batch of cuts (all-or-nothing)."""
    if not isinstance(items, list):
        raise CutValidationError(
            "BATCH_VALIDATION_FAILED",
            "add-batch input must be a JSON array of cut objects.",
            details=[{"index": -1, "code": "INVALID_PAYLOAD", "message": "Expected a JSON list."}],
        )

    staged = copy.deepcopy(ledger)
    added_leaves: List[CutLeaf] = []
    added_guards: List[DefeaterGuard] = []
    errors: List[Dict[str, Any]] = []

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            errors.append({"index": idx, "code": "INVALID_PAYLOAD", "message": "Batch item must be a JSON object."})
            continue
        try:
            # Optional inline source auto-ingest (eliminates scratch-file + ingest-source toil).
            if "source_text" in item and item["source_text"] is not None:
                raw_uri = item.get("source_uri")
                raw_src_text = item.get("source_text")
                raw_src_role = item.get("source_role")
                if raw_src_role is None:
                    raw_src_role = "research_notes"
                if not isinstance(raw_uri, str) or not raw_uri.strip():
                    raise CutValidationError(
                        "INVALID_PAYLOAD", "source_text requires a non-empty source_uri."
                    )
                if not isinstance(raw_src_text, str) or not raw_src_text.strip():
                    raise CutValidationError(
                        "INVALID_PAYLOAD", "source_text must be a non-empty string."
                    )
                if not isinstance(raw_src_role, str) or raw_src_role not in SOURCE_ROLES:
                    raise CutValidationError(
                        "INVALID_PAYLOAD",
                        f"Invalid source_role '{raw_src_role}'. Expected one of {SOURCE_ROLES}.",
                    )
                norm_uri = raw_uri.strip()
                if norm_uri not in staged.sources:
                    ingest_source(staged, norm_uri, raw_src_text, role=raw_src_role)
                else:
                    existing = staged.sources[norm_uri]
                    _, incoming_sha, _ = chunk_source_text(raw_src_text)
                    if existing.doc_sha256 != incoming_sha or existing.role != raw_src_role:
                        raise CutValidationError(
                            "SOURCE_ALREADY_EXISTS",
                            f"Source '{norm_uri}' already exists with different content or role "
                            f"(role={existing.role}, rev {existing.revision}). "
                            "Use 'glowworm cuts transport' to update an existing source.",
                        )

            leaf, guard = add_cut(
                staged,
                kind=item.get("kind", ""),
                authority=item.get("authority", ""),
                payload=item.get("payload", {}),
                speaker=item.get("speaker"),
                topic_key=item.get("topic_key"),
                core=item.get("core", False),
                source_uri=item.get("source_uri"),
                excerpt=item.get("excerpt"),
                occurrence=item.get("occurrence", 1),
                comment_id=item.get("comment_id"),
                supersedes=item.get("supersedes"),
                supersedes_reason=item.get("supersedes_reason", "Superseded by newer cut"),
            )
            added_leaves.append(leaf)
            if guard is not None:
                added_guards.append(guard)
        except CutValidationError as exc:
            errors.append({"index": idx, "code": exc.code, "message": exc.message})

    if errors:
        raise CutValidationError(
            "BATCH_VALIDATION_FAILED",
            f"Batch validation failed with {len(errors)} error(s); no cuts were written.",
            details=errors,
        )

    ledger.sources = staged.sources
    ledger.leaves = staged.leaves
    ledger.guards = staged.guards
    return added_leaves, added_guards


@dataclass
class AdvisoryChallenge:
    guard_id: str
    kind: str
    target_id: str
    defeater_id: Optional[str]
    guard_authority: str
    target_authority: str
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "guard_id": self.guard_id,
            "kind": self.kind,
            "target_id": self.target_id,
            "defeater_id": self.defeater_id,
            "guard_authority": self.guard_authority,
            "target_authority": self.target_authority,
            "reason": self.reason,
        }


@dataclass
class EvaluatedLeaf:
    leaf: CutLeaf
    status: str
    p_eff: int
    n_eff: int
    is_stale: bool
    reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.leaf.id,
            "kind": self.leaf.kind,
            "authority": self.leaf.authority,
            "speaker": self.leaf.speaker,
            "topic_key": self.leaf.topic_key,
            "core": self.leaf.core,
            "status": self.status,
            "polarity": {"p": self.p_eff, "n": self.n_eff},
            "is_stale": self.is_stale,
            "reason": self.reason,
            "source": self.leaf.source.to_dict(),
            "payload": dict(self.leaf.payload),
            "created_at": self.leaf.created_at,
        }


@dataclass
class EvaluationReport:
    binding: List[EvaluatedLeaf]
    contested: List[EvaluatedLeaf]
    stale: List[EvaluatedLeaf]
    advisory: List[EvaluatedLeaf]
    inactive: List[EvaluatedLeaf]
    advisory_challenges: List[AdvisoryChallenge]
    by_id: Dict[str, EvaluatedLeaf]


@dataclass
class EffectiveProfileResult:
    profile: VoiceProfile
    extra_banned_terms: List[str]
    extra_required_terms: List[str]
    applied_delta_ids: List[str]
    contested_deltas: List[Dict[str, Any]]
    stale_deltas: List[Dict[str, Any]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "profile": asdict(self.profile),
            "extra_banned_terms": list(self.extra_banned_terms),
            "extra_required_terms": list(self.extra_required_terms),
            "applied_delta_ids": list(self.applied_delta_ids),
            "contested_deltas": list(self.contested_deltas),
            "stale_deltas": list(self.stale_deltas),
        }


def _is_leaf_stale(ledger: CutLedger, leaf: CutLeaf) -> bool:
    uri = leaf.source.uri
    if not uri or uri not in ledger.sources or not leaf.source.paragraph_hashes:
        return False
    snap = ledger.sources[uri]
    current_hashes = {p.sha256 for p in snap.paragraphs}
    if leaf.source.revision != snap.revision:
        return True
    return not set(leaf.source.paragraph_hashes).issubset(current_hashes)


def _canonical_payload_key(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def evaluate_ledger(ledger: CutLedger) -> EvaluationReport:
    """Deterministically evaluate Belnap 4-state polarity, authority overrides, conflicts, and staleness."""
    leaves_by_id: Dict[str, CutLeaf] = {leaf.id: leaf for leaf in ledger.leaves}
    stale_map: Dict[str, bool] = {leaf.id: _is_leaf_stale(ledger, leaf) for leaf in ledger.leaves}

    # Track inactive status + reason per leaf id
    inactive_status: Dict[str, Tuple[str, str]] = {}
    retracted_ids: Set[str] = set()
    advisory_challenges: List[AdvisoryChallenge] = []
    explicit_contested_pairs: Set[FrozenSet[str]] = set()

    # Pass 2a: Direct retractions (opposes with defeater_id=None) first so retracted defeaters do not fire
    for g in ledger.guards:
        if g.kind == "opposes" and g.defeater_id is None and g.target_id in leaves_by_id:
            target = leaves_by_id[g.target_id]
            if AUTHORITY_RANK.get(g.authority, 0) >= AUTHORITY_RANK.get(target.authority, 0):
                retracted_ids.add(target.id)
                inactive_status[target.id] = ("RETRACTED", g.reason)
            else:
                advisory_challenges.append(
                    AdvisoryChallenge(
                        guard_id=g.id,
                        kind=g.kind,
                        target_id=target.id,
                        defeater_id=None,
                        guard_authority=g.authority,
                        target_authority=target.authority,
                        reason=g.reason,
                    )
                )

    # Pass 2b: Apply directed guards chronologically; retracted defeaters do not fire,
    # while forward-superseded defeaters retain their historical supersession of older leaves.
    for g in ledger.guards:
        if g.target_id not in leaves_by_id:
            continue
        if g.kind == "opposes" and g.defeater_id is None:
            continue
        if g.defeater_id is None or g.defeater_id not in leaves_by_id:
            continue
        if g.defeater_id in retracted_ids:
            continue

        target = leaves_by_id[g.target_id]
        defeater = leaves_by_id[g.defeater_id]
        g_rank = AUTHORITY_RANK.get(g.authority, 0)
        t_rank = AUTHORITY_RANK.get(target.authority, 0)
        d_rank = AUTHORITY_RANK.get(defeater.authority, 0)

        if g.kind == "supersedes":
            if g_rank >= t_rank and d_rank >= t_rank:
                inactive_status[target.id] = ("SUPERSEDED", g.reason)
                explicit_contested_pairs.discard(frozenset((target.id, defeater.id)))
            else:
                advisory_challenges.append(
                    AdvisoryChallenge(
                        guard_id=g.id,
                        kind=g.kind,
                        target_id=target.id,
                        defeater_id=defeater.id,
                        guard_authority=g.authority,
                        target_authority=target.authority,
                        reason=g.reason,
                    )
                )
        elif g.kind == "resolves_conflict":
            if g_rank >= max(t_rank, d_rank):
                inactive_status[target.id] = ("RESOLVED_INACTIVE", g.reason)
                explicit_contested_pairs.discard(frozenset((target.id, defeater.id)))
            else:
                advisory_challenges.append(
                    AdvisoryChallenge(
                        guard_id=g.id,
                        kind=g.kind,
                        target_id=target.id,
                        defeater_id=defeater.id,
                        guard_authority=g.authority,
                        target_authority=target.authority,
                        reason=g.reason,
                    )
                )
        elif g.kind == "opposes":
            if g_rank < t_rank or d_rank < t_rank:
                advisory_challenges.append(
                    AdvisoryChallenge(
                        guard_id=g.id,
                        kind=g.kind,
                        target_id=target.id,
                        defeater_id=defeater.id,
                        guard_authority=g.authority,
                        target_authority=target.authority,
                        reason=g.reason,
                    )
                )
            elif d_rank > t_rank:
                inactive_status[target.id] = ("SUPERSEDED", g.reason)
                explicit_contested_pairs.discard(frozenset((target.id, defeater.id)))
            elif target.authority != "reviewer_suggestion" and defeater.authority != "reviewer_suggestion":
                explicit_contested_pairs.add(frozenset((target.id, defeater.id)))

    # Step 3: Authority tiering & automatic topic_key collision detection among remaining binding leaves
    contested_ids: Set[str] = set()
    topic_groups: Dict[str, List[CutLeaf]] = {}
    for leaf in ledger.leaves:
        if leaf.id in inactive_status:
            continue
        if leaf.authority == "reviewer_suggestion":
            continue
        if leaf.topic_key:
            topic_groups.setdefault(leaf.topic_key, []).append(leaf)

    for topic, group in topic_groups.items():
        if len(group) < 2:
            continue
        max_rank = max(AUTHORITY_RANK[l.authority] for l in group)
        top_leaves: List[CutLeaf] = []
        for leaf in group:
            if AUTHORITY_RANK[leaf.authority] < max_rank:
                inactive_status[leaf.id] = (
                    "OVERRIDDEN_BY_AUTHORITY",
                    f"Overridden by higher-authority binding cut on topic '{topic}'.",
                )
            else:
                top_leaves.append(leaf)

        # Deduplicate exact identical normalized payloads at max_rank (keep earliest active)
        seen_payloads: Dict[str, str] = {}
        distinct_top: List[CutLeaf] = []
        for leaf in top_leaves:
            pkey = _canonical_payload_key(leaf.payload)
            if pkey in seen_payloads:
                inactive_status[leaf.id] = (
                    "DUPLICATE_INACTIVE",
                    f"Exact duplicate of '{seen_payloads[pkey]}' on topic '{topic}'.",
                )
            else:
                seen_payloads[pkey] = leaf.id
                distinct_top.append(leaf)

        if len(distinct_top) >= 2:
            for leaf in distinct_top:
                contested_ids.add(leaf.id)

    # Apply explicit opposes contention only when both opponents remain non-inactive after Step 3
    for pair in explicit_contested_pairs:
        if all(lid not in inactive_status for lid in pair):
            contested_ids.update(pair)

    # Step 4: Final bucketing
    binding: List[EvaluatedLeaf] = []
    contested: List[EvaluatedLeaf] = []
    stale: List[EvaluatedLeaf] = []
    advisory: List[EvaluatedLeaf] = []
    inactive: List[EvaluatedLeaf] = []
    by_id: Dict[str, EvaluatedLeaf] = {}

    for leaf in ledger.leaves:
        is_stale = stale_map[leaf.id]
        if leaf.id in inactive_status:
            st, reason = inactive_status[leaf.id]
            ev = EvaluatedLeaf(leaf=leaf, status=st, p_eff=0, n_eff=1, is_stale=is_stale, reason=reason)
            inactive.append(ev)
        elif leaf.authority == "reviewer_suggestion":
            ev = EvaluatedLeaf(
                leaf=leaf,
                status="ADVISORY",
                p_eff=1,
                n_eff=0,
                is_stale=is_stale,
                reason="Reviewer suggestion (non-binding advisory tier).",
            )
            advisory.append(ev)
        elif leaf.id in contested_ids:
            ev = EvaluatedLeaf(
                leaf=leaf,
                status="CONTESTED",
                p_eff=1,
                n_eff=1,
                is_stale=is_stale,
                reason=f"Unresolved equal-authority conflict on topic '{leaf.topic_key}'." if leaf.topic_key else "Explicit equal-authority conflict.",
            )
            contested.append(ev)
        elif is_stale:
            ev = EvaluatedLeaf(
                leaf=leaf,
                status="STALE",
                p_eff=1,
                n_eff=0,
                is_stale=True,
                reason=f"Source '{leaf.source.uri}' modified; supporting paragraph hash changed.",
            )
            stale.append(ev)
        else:
            ev = EvaluatedLeaf(
                leaf=leaf,
                status="ACTIVE",
                p_eff=1,
                n_eff=0,
                is_stale=False,
                reason=None,
            )
            binding.append(ev)
        by_id[leaf.id] = ev

    return EvaluationReport(
        binding=binding,
        contested=contested,
        stale=stale,
        advisory=advisory,
        inactive=inactive,
        advisory_challenges=advisory_challenges,
        by_id=by_id,
    )


def resolve_effective_profile(
    ledger: CutLedger,
    report: Optional[EvaluationReport] = None,
) -> EffectiveProfileResult:
    """Reconstruct the effective VoiceProfile via Lifting Scheme (baseline predictor + active deltas)."""
    rep = report if report is not None else evaluate_ledger(ledger)
    profile = resolve_voice_profile(
        voice=ledger.base_voice.voice,
        executive_weight=ledger.base_voice.executive_weight,
        technical_weight=ledger.base_voice.technical_weight,
        mix=ledger.base_voice.mix,
    )

    extra_banned: Set[str] = set()
    extra_required: Set[str] = set()
    applied_ids: List[str] = []

    for ev in rep.binding:
        if ev.leaf.kind != "delta":
            continue
        field_name = ev.leaf.payload["field"]
        value = ev.leaf.payload["value"]
        if field_name == "banned_terms":
            extra_banned.update(value)
        elif field_name == "required_terms":
            extra_required.update(value)
        elif field_name in TUNABLE_VOICE_FIELDS:
            profile = dataclass_replace(profile, **{field_name: value})
        applied_ids.append(ev.leaf.id)

    contested_deltas = [
        {"id": ev.leaf.id, "field": ev.leaf.payload.get("field"), "value": ev.leaf.payload.get("value"), "authority": ev.leaf.authority}
        for ev in rep.contested
        if ev.leaf.kind == "delta"
    ]
    stale_deltas = [
        {"id": ev.leaf.id, "field": ev.leaf.payload.get("field"), "value": ev.leaf.payload.get("value"), "authority": ev.leaf.authority}
        for ev in rep.stale
        if ev.leaf.kind == "delta"
    ]

    return EffectiveProfileResult(
        profile=profile,
        extra_banned_terms=sorted(extra_banned),
        extra_required_terms=sorted(extra_required),
        applied_delta_ids=applied_ids,
        contested_deltas=contested_deltas,
        stale_deltas=stale_deltas,
    )


@dataclass
class TransportResult:
    uri: str
    revision: int
    transported_ids: List[str]
    stale_ids: List[str]
    removed_paragraph_count: int
    added_paragraph_count: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "uri": self.uri,
            "revision": self.revision,
            "transported_ids": list(self.transported_ids),
            "stale_ids": list(self.stale_ids),
            "removed_paragraph_count": self.removed_paragraph_count,
            "added_paragraph_count": self.added_paragraph_count,
        }


def _relocate_span_in_transported_paragraphs(
    new_snapshot: SourceSnapshot,
    paragraph_hashes: List[str],
    excerpt: str,
) -> Optional[List[int]]:
    """Re-locate excerpt within matching transported paragraph(s) to compute shifted codepoint char_span."""
    if not paragraph_hashes or not excerpt:
        return None
    norm_excerpt = _normalize_newlines(excerpt)
    if len(paragraph_hashes) == 1:
        target_hash = paragraph_hashes[0]
        for p in new_snapshot.paragraphs:
            if p.sha256 == target_hash:
                pos = p.text.find(norm_excerpt)
                if pos != -1:
                    return [p.start_char + pos, p.start_char + pos + len(norm_excerpt)]
                collapsed_p, orig_spans = _collapse_whitespace_with_map(p.text)
                collapsed_ex, _ = _collapse_whitespace_with_map(norm_excerpt)
                if collapsed_ex:
                    c_pos = collapsed_p.find(collapsed_ex)
                    if c_pos != -1:
                        s_rel = orig_spans[c_pos][0]
                        e_rel = orig_spans[c_pos + len(collapsed_ex) - 1][1]
                        return [p.start_char + s_rel, p.start_char + e_rel]
    # Multi-paragraph fallback: re-anchor against full new snapshot
    try:
        span, _, _, _ = anchor_excerpt(new_snapshot, norm_excerpt, occurrence=1)
        return span
    except CutValidationError:
        return None


def transport_source(ledger: CutLedger, uri: str, new_text: str) -> TransportResult:
    """Advance an ingested source to rev+1, auto-transporting cuts whose paragraph hashes all survive."""
    uri = uri.strip() if isinstance(uri, str) else ""
    if uri not in ledger.sources:
        raise CutValidationError("SOURCE_NOT_FOUND", f"Source '{uri}' has not been ingested into ledger '{ledger.article_id}'.")

    old_snap = ledger.sources[uri]
    _, new_doc_sha, new_paragraphs = chunk_source_text(new_text)
    new_rev = old_snap.revision + 1
    new_snap = SourceSnapshot(
        uri=uri,
        revision=new_rev,
        doc_sha256=new_doc_sha,
        ingested_at=utc_now_iso(),
        paragraphs=new_paragraphs,
        role=old_snap.role,
    )

    old_hashes = {p.sha256 for p in old_snap.paragraphs}
    new_hashes = {p.sha256 for p in new_paragraphs}
    removed_hashes = old_hashes - new_hashes
    added_hashes = new_hashes - old_hashes

    prior_report = evaluate_ledger(ledger)
    inactive_ids = {ev.leaf.id for ev in prior_report.inactive}

    transported_ids: List[str] = []
    stale_ids: List[str] = []

    for leaf in ledger.leaves:
        if leaf.id in inactive_ids:
            continue
        if leaf.source.uri != uri:
            continue
        if not leaf.source.paragraph_hashes:
            leaf.source.revision = new_rev
            transported_ids.append(leaf.id)
            continue

        if set(leaf.source.paragraph_hashes).issubset(new_hashes):
            if leaf.source.excerpt:
                shifted = _relocate_span_in_transported_paragraphs(
                    new_snap, leaf.source.paragraph_hashes, leaf.source.excerpt
                )
                if shifted is not None:
                    leaf.source.char_span = shifted
            leaf.source.revision = new_rev
            transported_ids.append(leaf.id)
        else:
            stale_ids.append(leaf.id)

    ledger.sources[uri] = new_snap
    return TransportResult(
        uri=uri,
        revision=new_rev,
        transported_ids=transported_ids,
        stale_ids=stale_ids,
        removed_paragraph_count=len(removed_hashes),
        added_paragraph_count=len(added_hashes),
    )


def _compact_core_entry(leaf: CutLeaf) -> Dict[str, Any]:
    compact_payload = {
        k: v
        for k, v in leaf.payload.items()
        if v is not None and v != [] and v != ""
    }
    entry: Dict[str, Any] = {
        "id": leaf.id,
        "kind": leaf.kind,
        "authority": leaf.authority,
        "payload": compact_payload,
    }
    if leaf.topic_key:
        entry["topic_key"] = leaf.topic_key
    return entry


def select_core(
    ledger: CutLedger,
    report: Optional[EvaluationReport] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Select standing Core cuts sorted by (authority DESC, created_at ASC, id ASC) within core_cap."""
    rep = report if report is not None else evaluate_ledger(ledger)
    candidates = [ev.leaf for ev in rep.binding if ev.leaf.core]
    candidates.sort(key=lambda l: (-AUTHORITY_RANK[l.authority], l.created_at, l.id))

    selected: List[Dict[str, Any]] = []
    overflow_ids: List[str] = []
    used_chars = 0

    for leaf in candidates:
        entry = _compact_core_entry(leaf)
        entry_chars = len(json.dumps(entry, separators=(",", ":"), ensure_ascii=False))
        if len(selected) < ledger.core_cap.max_items and (used_chars + entry_chars) <= ledger.core_cap.max_chars:
            selected.append(entry)
            used_chars += entry_chars
        else:
            overflow_ids.append(leaf.id)

    return selected, overflow_ids


def query_cuts(
    ledger: CutLedger,
    *,
    status: Optional[str] = None,
    kind: Optional[str] = None,
    authority: Optional[str] = None,
    topic: Optional[str] = None,
    core_only: bool = False,
) -> List[Dict[str, Any]]:
    """Return a filtered JSON-ready list of evaluated cuts."""
    rep = evaluate_ledger(ledger)
    if status is None:
        pool = list(rep.by_id.values())
    else:
        st = status.strip().lower()
        bucket_map = {
            "active": rep.binding,
            "binding": rep.binding,
            "contested": rep.contested,
            "stale": rep.stale,
            "advisory": rep.advisory,
            "inactive": rep.inactive,
        }
        if st not in bucket_map:
            raise CutValidationError(
                "INVALID_PAYLOAD",
                f"Unknown query status '{status}'. Expected one of active, contested, stale, advisory, inactive.",
            )
        pool = bucket_map[st]

    results: List[Dict[str, Any]] = []
    for ev in pool:
        if kind and ev.leaf.kind != kind:
            continue
        if authority and ev.leaf.authority != authority:
            continue
        if topic and ev.leaf.topic_key != topic:
            continue
        if core_only and not ev.leaf.core:
            continue
        results.append(ev.to_dict())
    return results


def build_brief(
    ledger: CutLedger,
    *,
    include_advisory: bool = False,
    core_only: bool = False,
) -> Dict[str, Any]:
    """Build the compact one-shot wake-up / Claude handoff JSON packet (no raw source text)."""
    rep = evaluate_ledger(ledger)
    eff = resolve_effective_profile(ledger, report=rep)
    core_items, core_overflow_ids = select_core(ledger, report=rep)

    kind_to_bucket = {
        "rule": "rules",
        "evidence": "evidence",
        "quote": "quotes",
        "prohibition": "prohibitions",
        "delta": "deltas",
        "voice_anchor": "voice_anchors",
    }
    binding_grouped: Dict[str, List[Dict[str, Any]]] = {
        "rules": [],
        "evidence": [],
        "quotes": [],
        "prohibitions": [],
        "deltas": [],
        "voice_anchors": [],
    }
    for ev in rep.binding:
        if core_only and not ev.leaf.core:
            continue
        bkey = kind_to_bucket[ev.leaf.kind]
        binding_grouped[bkey].append(ev.to_dict())

    sources_summary = {
        uri: {
            "role": snap.role,
            "revision": snap.revision,
            "doc_sha256": snap.doc_sha256,
            "paragraph_count": len(snap.paragraphs),
        }
        for uri, snap in ledger.sources.items()
    }

    return {
        "ok": True,
        "article_id": ledger.article_id,
        "has_blockers": bool(rep.contested or rep.stale),
        "effective_profile": eff.to_dict(),
        "core": core_items,
        "core_overflow_ids": core_overflow_ids,
        "binding": binding_grouped,
        "contested": [ev.to_dict() for ev in rep.contested],
        "stale": [ev.to_dict() for ev in rep.stale],
        "advisory_count": len(rep.advisory),
        "advisory": [ev.to_dict() for ev in rep.advisory] if include_advisory else [],
        "advisory_challenges": [ch.to_dict() for ch in rep.advisory_challenges],
        "sources": sources_summary,
    }


def build_inspect_summary(ledger: CutLedger) -> Dict[str, Any]:
    """Build a read-only structured JSON inspection summary of a ledger (writes zero files)."""
    rep = evaluate_ledger(ledger)
    eff = resolve_effective_profile(ledger, report=rep)
    core_items, overflow_ids = select_core(ledger, report=rep)

    evaluated_by_id: Dict[str, Any] = {}
    for bucket_name, items in (
        ("binding", rep.binding),
        ("contested", rep.contested),
        ("stale", rep.stale),
        ("advisory", rep.advisory),
        ("inactive", rep.inactive),
    ):
        for ev in items:
            evaluated_by_id[ev.leaf.id] = (bucket_name, ev.reason)

    sources_out = [
        {
            "uri": uri,
            "role": snap.role,
            "revision": snap.revision,
            "paragraph_count": len(snap.paragraphs),
            "doc_sha256": snap.doc_sha256,
        }
        for uri, snap in ledger.sources.items()
    ]
    leaves_out = []
    for leaf in ledger.leaves:
        status, reason = evaluated_by_id.get(leaf.id, ("inactive", ""))
        leaves_out.append(
            {
                "id": leaf.id,
                "kind": leaf.kind,
                "authority": leaf.authority,
                "status": status,
                "reason": reason,
                "core": leaf.core,
                "topic_key": leaf.topic_key,
                "source_uri": leaf.source.uri,
                "payload": dict(leaf.payload),
            }
        )
    guards_out = [g.to_dict() for g in ledger.guards]
    return {
        "ok": True,
        "schema_version": ledger.schema_version,
        "article_id": ledger.article_id,
        "updated_at": ledger.updated_at,
        "profile": {
            "name": eff.profile.name,
            "executive_weight": eff.profile.executive_weight,
            "technical_weight": eff.profile.technical_weight,
            "applied_delta_ids": list(eff.applied_delta_ids),
        },
        "status_counts": {
            "binding": len(rep.binding),
            "contested": len(rep.contested),
            "stale": len(rep.stale),
            "advisory": len(rep.advisory),
            "inactive": len(rep.inactive),
            "core": len(core_items),
            "core_max_items": ledger.core_cap.max_items,
            "core_overflow": len(overflow_ids),
        },
        "sources": sources_out,
        "leaves": leaves_out,
        "guards": guards_out,
    }


def format_inspect_report(ledger: CutLedger) -> str:
    """Format a human-readable stdout inspection summary (writes zero files)."""
    rep = evaluate_ledger(ledger)
    eff = resolve_effective_profile(ledger, report=rep)
    core_items, overflow_ids = select_core(ledger, report=rep)

    lines = [
        f"Glowworm Memory Box — {ledger.article_id} (schema v{ledger.schema_version})",
        (
            f"  Profile: {eff.profile.name} "
            f"(Executive={eff.profile.executive_weight:.2f}, Technical={eff.profile.technical_weight:.2f}, "
            f"applied_deltas={len(eff.applied_delta_ids)})"
        ),
        (
            f"  Counts: binding={len(rep.binding)} | contested={len(rep.contested)} | "
            f"stale={len(rep.stale)} | advisory={len(rep.advisory)} | inactive={len(rep.inactive)} | "
            f"core={len(core_items)}/{ledger.core_cap.max_items}"
        ),
    ]

    if ledger.sources:
        lines.append("  Sources:")
        for uri, snap in ledger.sources.items():
            lines.append(
                f"    - {uri} (role={snap.role}, rev {snap.revision}, "
                f"{len(snap.paragraphs)} paragraphs, sha256={snap.doc_sha256[:12]})"
            )

    if rep.contested:
        lines.append(f"  [BLOCKER] Contested Cuts ({len(rep.contested)}):")
        for ev in rep.contested:
            lines.append(f"    - {ev.leaf.id} [{ev.leaf.authority}] ({ev.leaf.kind}) topic={ev.leaf.topic_key}: {ev.reason}")

    if rep.stale:
        lines.append(f"  [BLOCKER] Stale Cuts ({len(rep.stale)}):")
        for ev in rep.stale:
            lines.append(f"    - {ev.leaf.id} [{ev.leaf.authority}] ({ev.leaf.kind}) source={ev.leaf.source.uri}: {ev.reason}")

    if core_items:
        lines.append(f"  Standing Core ({len(core_items)}):")
        for item in core_items:
            lines.append(f"    - {item['id']} [{item['authority']}] ({item['kind']}): {json.dumps(item['payload'], ensure_ascii=False)}")
    if overflow_ids:
        lines.append(f"  Core Overflow IDs: {', '.join(overflow_ids)}")

    if rep.binding:
        lines.append(f"  Binding Cuts ({len(rep.binding)}):")
        for ev in rep.binding:
            lines.append(f"    - {ev.leaf.id} [{ev.leaf.authority}] ({ev.leaf.kind}): {json.dumps(ev.leaf.payload, ensure_ascii=False)}")

    if rep.advisory:
        lines.append(f"  Advisory Suggestions ({len(rep.advisory)}):")
        for ev in rep.advisory:
            lines.append(f"    - {ev.leaf.id} [reviewer_suggestion] ({ev.leaf.kind}): {json.dumps(ev.leaf.payload, ensure_ascii=False)}")

    if rep.advisory_challenges:
        lines.append(f"  Advisory Challenges ({len(rep.advisory_challenges)}):")
        for ch in rep.advisory_challenges:
            lines.append(f"    - {ch.guard_id} ({ch.guard_authority} vs {ch.target_authority}) on {ch.target_id}: {ch.reason}")

    return "\n".join(lines)



