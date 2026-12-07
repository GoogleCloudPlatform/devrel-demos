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
"""Deterministic Markdown -> `gdocs mutate batch` JSON converter for Glowworm V2.

Zero-dependency Python 3.12+ stdlib module. Emits schema-compliant operation arrays
ready for `gdocs mutate batch <DOC_ID> --replace-all --tab <TAB_ID> -f batch.json`
while preserving the host document's default `namedStyles` (no custom font/color/size
overrides unless explicitly requested) and explicitly resetting `bold`/`italic` on
every `rich-text` run to prevent Google Docs formatting bleed.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple


_SAFE_URL_SCHEMES = ("https://", "http://", "mailto:")
_HR_RE = re.compile(r"^([-*_])(?:\s*\1){2,}$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET_RE = re.compile(r"^[*+-]\s+(.*)$")
_NUMBERED_RE = re.compile(r"^\d+\.\s+(.*)$")
_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?$")
_SUBTITLE_ITALIC_RE = re.compile(r"^\*([^*\n]+)\*$")

_URL_PATTERN = r"(?:[^\s()]+|\([^\s()]*\))+"
_LINK_LABEL_PATTERN = r"(?:[^\]\\\n]|\\.)+"
_LINK_RE = re.compile(rf"\[({_LINK_LABEL_PATTERN})\]\(({_URL_PATTERN})\)")

# Token order:
# 1. Markdown links (supports balanced parentheses in URLs & styled/escaped labels inside `[...]`)
# 2. Bold-italic (`***...***`)
# 3. Bold (`**...**`, allowing nested single `*italic*` and inline `` `code` ``)
# 4. Italic (`*...*` or `_..._`)
# 5. Inline code (`` `...` ``)
# 6. Backslash-escaped markdown punctuation (`\*`, `\_`, `` \` ``, `\\`, `\[`, `\]`)
_INLINE_TOKEN_RE = re.compile(
    rf"(\[{_LINK_LABEL_PATTERN}\]\({_URL_PATTERN}\)"
    r"|\*\*\*[^*\n]+\*\*\*"
    r"|\*\*(?!\*)[^\n]+?\*\*(?!\*)"
    r"|(?<!\*)\*(?!\*)[^*\n]+(?<!\*)\*(?!\*)"
    r"|(?<!\w)_[^_\n]+_(?!\w)"
    r"|`[^`\n]+`"
    r"|\\[*_`\\\[\]])"
)


def _is_safe_url(url: str) -> bool:
    low = url.strip().lower()
    return any(low.startswith(prefix) for prefix in _SAFE_URL_SCHEMES)


def _strip_heading_markdown(text: str) -> str:
    s = _LINK_RE.sub(r"\1", text)
    s = re.sub(r"\\([*_`|\\\[\]])", r"\1", s)
    s = re.sub(r"[*_`~]", "", s)
    return s.strip()


def _make_run(text: str, *, bold: bool = False, italic: bool = False, url: Optional[str] = None) -> Dict[str, Any]:
    run: Dict[str, Any] = {
        "text": text,
        "bold": bool(bold),
        "italic": bool(italic),
    }
    if url and _is_safe_url(url):
        run["url"] = url.strip()
    return run


def _append_run(out: List[Dict[str, Any]], run: Dict[str, Any]) -> None:
    """Append a run, coalescing adjacent runs with identical styling and URL."""
    if not run["text"]:
        return
    if (
        out
        and out[-1]["bold"] == run["bold"]
        and out[-1]["italic"] == run["italic"]
        and out[-1].get("url") == run.get("url")
    ):
        out[-1]["text"] += run["text"]
    else:
        out.append(run)


def _parse_inline_recursive(
    text: str,
    *,
    bold: bool,
    italic: bool,
    url: Optional[str],
    out: List[Dict[str, Any]],
) -> None:
    pos = 0
    for m in _INLINE_TOKEN_RE.finditer(text):
        if m.start() > pos:
            _append_run(out, _make_run(text[pos : m.start()], bold=bold, italic=italic, url=url))
        tok = m.group(0)
        if tok.startswith("\\") and len(tok) == 2:
            _append_run(out, _make_run(tok[1], bold=bold, italic=italic, url=url))
        elif tok.startswith("["):
            lm = _LINK_RE.fullmatch(tok)
            if lm is not None:
                link_url = lm.group(2) if _is_safe_url(lm.group(2)) else None
                _parse_inline_recursive(
                    lm.group(1),
                    bold=bold,
                    italic=italic,
                    url=link_url if link_url is not None else url,
                    out=out,
                )
            else:
                _append_run(out, _make_run(tok, bold=bold, italic=italic, url=url))
        elif tok.startswith("***") and tok.endswith("***") and len(tok) > 6:
            _parse_inline_recursive(tok[3:-3], bold=True, italic=True, url=url, out=out)
        elif tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
            _parse_inline_recursive(tok[2:-2], bold=True, italic=italic, url=url, out=out)
        elif tok.startswith("*") and tok.endswith("*") and len(tok) > 2:
            _parse_inline_recursive(tok[1:-1], bold=bold, italic=True, url=url, out=out)
        elif tok.startswith("_") and tok.endswith("_") and len(tok) > 2:
            _parse_inline_recursive(tok[1:-1], bold=bold, italic=True, url=url, out=out)
        elif tok.startswith("`") and tok.endswith("`") and len(tok) > 2:
            _append_run(out, _make_run(tok[1:-1], bold=bold, italic=italic, url=url))
        pos = m.end()

    if pos < len(text):
        _append_run(out, _make_run(text[pos:], bold=bold, italic=italic, url=url))


def parse_inline_runs(text: str) -> List[Dict[str, Any]]:
    """Parse inline Markdown into Google Docs `rich-text` runs with explicit style resets."""
    runs: List[Dict[str, Any]] = []
    _parse_inline_recursive(text, bold=False, italic=False, url=None, out=runs)
    if not runs:
        runs.append(_make_run(text, bold=False, italic=False))
    return runs


def _parse_table_row(line: str) -> List[str]:
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|") and not inner.endswith(r"\|"):
        inner = inner[:-1]
    cells = re.split(r"(?<!\\)\|", inner)
    return [_strip_heading_markdown(cell.strip().replace(r"\|", "|")) for cell in cells]


def _iter_named_styles_blocks(doc_json: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Collect namedStyles dictionaries from both single-tab and multi-tab Docs REST JSON."""
    found: List[Dict[str, Any]] = []
    if isinstance(doc_json.get("namedStyles"), dict):
        found.append(doc_json["namedStyles"])

    def walk_tabs(tabs: Any) -> None:
        if not isinstance(tabs, list):
            return
        for tab in tabs:
            if not isinstance(tab, dict):
                continue
            dt = tab.get("documentTab")
            if isinstance(dt, dict) and isinstance(dt.get("namedStyles"), dict):
                found.append(dt["namedStyles"])
            walk_tabs(tab.get("childTabs"))

    walk_tabs(doc_json.get("tabs"))
    return found


def detect_zero_pt_spacing(doc_json: Dict[str, Any]) -> bool:
    """Return True if the host Google Doc's NORMAL_TEXT style sets 0 PT spacing above/below.

    When NORMAL_TEXT lacks vertical spacing (or no explicit non-zero spaceAbove/spaceBelow
    is found), Glowworm inserts blank NORMAL_TEXT spacer paragraphs between body blocks.
    """
    if not isinstance(doc_json, dict):
        return True
    for ns in _iter_named_styles_blocks(doc_json):
        styles = ns.get("styles")
        if not isinstance(styles, list):
            continue
        for style in styles:
            if not isinstance(style, dict) or style.get("namedStyleType") != "NORMAL_TEXT":
                continue
            pstyle = style.get("paragraphStyle") or {}
            if not isinstance(pstyle, dict):
                continue
            above_obj = pstyle.get("spaceAbove")
            below_obj = pstyle.get("spaceBelow")
            above = above_obj.get("magnitude", 0) if isinstance(above_obj, dict) else 0
            below = below_obj.get("magnitude", 0) if isinstance(below_obj, dict) else 0
            try:
                if float(above or 0) > 0.0 or float(below or 0) > 0.0:
                    return False
            except (TypeError, ValueError):
                continue
    return True


def markdown_to_gdocs_batch(
    markdown_text: str,
    *,
    spacer_paragraphs: bool = True,
) -> List[Dict[str, Any]]:
    """Convert Markdown text into a `gdocs mutate batch` JSON operations list."""
    lines = markdown_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: List[Tuple[str, Any]] = []

    idx = 0
    n = len(lines)
    para_lines: List[str] = []

    def flush_para() -> None:
        if not para_lines:
            return
        merged = " ".join(x.strip() for x in para_lines if x.strip()).strip()
        para_lines.clear()
        if merged:
            blocks.append(("paragraph", merged))

    while idx < n:
        raw = lines[idx]
        stripped = raw.strip()

        # Fenced code block
        if stripped.startswith("```"):
            flush_para()
            code_lines: List[str] = []
            idx += 1
            while idx < n and not lines[idx].strip().startswith("```"):
                code_lines.append(lines[idx])
                idx += 1
            if idx < n:
                idx += 1  # consume closing fence
            code_body = "\n".join(code_lines).rstrip("\n")
            if code_body:
                blocks.append(("code", code_body))
            continue

        if not stripped:
            flush_para()
            idx += 1
            continue

        # Horizontal rule
        if _HR_RE.match(stripped):
            flush_para()
            blocks.append(("hr", None))
            idx += 1
            continue

        # Heading (#..######)
        hm = _HEADING_RE.match(stripped)
        if hm:
            flush_para()
            level = str(len(hm.group(1)))
            text = _strip_heading_markdown(hm.group(2))
            if text:
                blocks.append(("heading", (level, text)))
            idx += 1
            continue

        # Markdown table (header + separator + rows); require '|' in separator to avoid Setext '---'
        if (
            "|" in stripped
            and idx + 1 < n
            and "|" in lines[idx + 1]
            and _TABLE_SEP_RE.match(lines[idx + 1].strip())
        ):
            flush_para()
            rows = [_parse_table_row(stripped)]
            idx += 2  # skip header + separator
            while idx < n:
                row_s = lines[idx].strip()
                if not row_s or "|" not in row_s or _HR_RE.match(row_s):
                    break
                rows.append(_parse_table_row(row_s))
                idx += 1
            col_count = max((len(r) for r in rows), default=0)
            if col_count > 0:
                padded = [r + [""] * (col_count - len(r)) for r in rows]
                blocks.append(("table", padded))
            continue

        # Bullet list item
        bm = _BULLET_RE.match(stripped)
        if bm:
            flush_para()
            item_lines = [bm.group(1).strip()]
            idx += 1
            # Consume indented continuation lines belonging to this bullet
            while idx < n and lines[idx].startswith(("  ", "\t")) and lines[idx].strip():
                nxt = lines[idx].strip()
                if _BULLET_RE.match(nxt) or _NUMBERED_RE.match(nxt) or nxt.startswith("```"):
                    break
                item_lines.append(nxt)
                idx += 1
            blocks.append(("bullet", " ".join(item_lines).strip()))
            continue

        # Numbered list item
        nm = _NUMBERED_RE.match(stripped)
        if nm:
            flush_para()
            item_lines = [nm.group(1).strip()]
            idx += 1
            while idx < n and lines[idx].startswith(("  ", "\t")) and lines[idx].strip():
                nxt = lines[idx].strip()
                if _BULLET_RE.match(nxt) or _NUMBERED_RE.match(nxt) or nxt.startswith("```"):
                    break
                item_lines.append(nxt)
                idx += 1
            blocks.append(("numbered", " ".join(item_lines).strip()))
            continue

        # Blockquote (> ...)
        if stripped.startswith(">"):
            flush_para()
            quote_lines: List[str] = []
            while idx < n and lines[idx].strip().startswith(">"):
                q_text = lines[idx].strip()[1:].strip()
                if q_text:
                    quote_lines.append(q_text)
                idx += 1
            merged_q = " ".join(quote_lines).strip()
            if merged_q:
                blocks.append(("blockquote", merged_q))
            continue

        # Standard prose line (grouped into paragraph until blank line or structural block)
        para_lines.append(stripped)
        idx += 1

    flush_para()

    # Promote a single italic paragraph immediately following the opening H1 to SUBTITLE
    if (
        len(blocks) >= 2
        and blocks[0][0] == "heading"
        and blocks[0][1][0] == "1"
        and blocks[1][0] == "paragraph"
    ):
        sub_match = _SUBTITLE_ITALIC_RE.fullmatch(blocks[1][1].strip())
        if sub_match is not None:
            blocks[1] = ("heading", ("SUBTITLE", _strip_heading_markdown(sub_match.group(1))))

    ops: List[Dict[str, Any]] = []
    prev_cat: Optional[str] = None

    def maybe_spacer(curr_cat: str) -> None:
        if not spacer_paragraphs or prev_cat is None:
            return
        # Headings and horizontal rules carry their own spacing; add spacers between
        # body/bullet/numbered/table/code blocks (but not between adjacent items of the same list type).
        if prev_cat in ("heading", "hr") or curr_cat in ("heading", "hr"):
            return
        if prev_cat == curr_cat and curr_cat in ("bullet", "numbered"):
            return
        ops.append({"op": "append", "text": "", "bold": False, "italic": False})

    for kind, payload in blocks:
        if kind == "heading":
            level, text = payload
            ops.append({"op": "heading", "level": level, "text": text})
            prev_cat = "heading"
        elif kind == "hr":
            ops.append({"op": "horizontal-rule"})
            prev_cat = "hr"
        elif kind == "bullet":
            maybe_spacer("bullet")
            ops.append(
                {
                    "op": "rich-text",
                    "bullet_preset": "BULLET_DISC_CIRCLE_SQUARE",
                    "runs": parse_inline_runs(payload),
                }
            )
            prev_cat = "bullet"
        elif kind == "numbered":
            maybe_spacer("numbered")
            ops.append(
                {
                    "op": "rich-text",
                    "bullet_preset": "NUMBERED_DECIMAL_ALPHA_ROMAN",
                    "runs": parse_inline_runs(payload),
                }
            )
            prev_cat = "numbered"
        elif kind == "table":
            maybe_spacer("table")
            ops.append(
                {
                    "op": "insert-table",
                    "table_data": payload,
                    "table_header_bold": True,
                }
            )
            prev_cat = "table"
        elif kind == "code":
            maybe_spacer("code")
            ops.append(
                {
                    "op": "append",
                    "text": payload,
                    "bold": False,
                    "italic": False,
                    "indent_start": 18,
                    "paragraph_bg_color": "#f8f9fa",
                }
            )
            prev_cat = "code"
        elif kind == "blockquote":
            maybe_spacer("body")
            runs = parse_inline_runs(payload)
            for run in runs:
                run["italic"] = True
            ops.append(
                {
                    "op": "rich-text",
                    "indent_start": 36,
                    "indent_end": 36,
                    "runs": runs,
                }
            )
            prev_cat = "body"
        else:  # paragraph
            maybe_spacer("body")
            ops.append({"op": "rich-text", "runs": parse_inline_runs(payload)})
            prev_cat = "body"

    return ops
