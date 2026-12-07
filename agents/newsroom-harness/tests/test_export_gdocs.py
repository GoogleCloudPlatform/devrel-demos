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
"""Unit and CLI tests for deterministic Markdown -> Google Docs batch JSON exporter."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from glowworm.cli import main as cli_main
from glowworm.export_gdocs import (
    detect_zero_pt_spacing,
    markdown_to_gdocs_batch,
    parse_inline_runs,
)


class TestExportGDocsBatch(unittest.TestCase):
    def test_parse_inline_runs_resets_styles_handles_nested_links_and_blocks_unsafe_urls(self) -> None:
        runs = parse_inline_runs(
            "Meet **Agentic build with [Antigravity](https://antigravity.google/):** "
            "run *fast* `pytest` via [Docs](https://cloud.google.com/docs) and "
            "[bad](javascript:alert(1)) or [also-bad](data:text/html,hi)."
        )
        # Every run explicitly resets bold & italic to avoid Google Docs style bleed
        for run in runs:
            self.assertIn("bold", run)
            self.assertIn("italic", run)
            self.assertNotIn("font_family", run)

        antigravity = [r for r in runs if r["text"] == "Antigravity"]
        self.assertEqual(len(antigravity), 1)
        self.assertTrue(antigravity[0]["bold"])
        self.assertFalse(antigravity[0]["italic"])
        self.assertEqual(antigravity[0]["url"], "https://antigravity.google/")

        fast = [r for r in runs if r["text"] == "fast"]
        self.assertEqual(len(fast), 1)
        self.assertFalse(fast[0]["bold"])
        self.assertTrue(fast[0]["italic"])

        docs = [r for r in runs if r["text"] == "Docs"]
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["url"], "https://cloud.google.com/docs")

        bad_runs = [r for r in runs if "bad" in r["text"]]
        self.assertTrue(bad_runs)
        for r in bad_runs:
            self.assertNotIn("url", r)
        joined_text = "".join(r["text"] for r in runs)
        self.assertIn("bad", joined_text)
        self.assertIn("also-bad", joined_text)
        self.assertNotIn("javascript:", joined_text)
        self.assertNotIn("data:text/html", joined_text)

    def test_markdown_to_gdocs_batch_headings_subtitle_lists_tables_code_and_spacers(self) -> None:
        md = """# Building Smarter Robots

*Distill simulation-trained policies onto edge hardware.*

Opening paragraph that wraps across
two source lines cleanly.

* **First pillar.** Concrete detail with [Cloud Run](https://cloud.google.com/run).
* Second pillar. Plain lead sentence.

1. Run validation first.
2. Export checkpoint.

*Later body italic note stays normal rich-text, not subtitle.*

## Comparison

| Layer | Latency |
| --- | --- |
| Cloud | 2s |
| Edge | 10ms |

```bash
python3 train.py --episodes 50
```

---

> "Counterintuitively, you don't. You lock it inside a fake one."

Final wrap-up paragraph.
"""
        ops = markdown_to_gdocs_batch(md, spacer_paragraphs=True)
        # First op is H1, second is SUBTITLE (no spacer between H1 and SUBTITLE!)
        self.assertEqual(ops[0], {"op": "heading", "level": "1", "text": "Building Smarter Robots"})
        self.assertEqual(
            ops[1],
            {"op": "heading", "level": "SUBTITLE", "text": "Distill simulation-trained policies onto edge hardware."},
        )
        # Third op is merged paragraph directly after SUBTITLE (headings handle own spacing)
        self.assertEqual(ops[2]["op"], "rich-text")
        self.assertEqual(
            "".join(r["text"] for r in ops[2]["runs"]),
            "Opening paragraph that wraps across two source lines cleanly.",
        )

        # Spacer inserted between paragraph and bullets
        self.assertEqual(ops[3], {"op": "append", "text": "", "bold": False, "italic": False})
        self.assertEqual(ops[4]["op"], "rich-text")
        self.assertEqual(ops[4]["bullet_preset"], "BULLET_DISC_CIRCLE_SQUARE")

        # Numbered list uses numbered preset and gets a spacer between bullet list -> numbered list
        numbered = [op for op in ops if op.get("bullet_preset") == "NUMBERED_DECIMAL_ALPHA_ROMAN"]
        self.assertEqual(len(numbered), 2)
        first_num_idx = ops.index(numbered[0])
        self.assertEqual(
            ops[first_num_idx - 1],
            {"op": "append", "text": "", "bold": False, "italic": False},
        )

        # Later italic paragraph is NOT turned into SUBTITLE
        subtitles = [op for op in ops if op.get("op") == "heading" and op.get("level") == "SUBTITLE"]
        self.assertEqual(len(subtitles), 1)
        later_italic = [
            op
            for op in ops
            if op.get("op") == "rich-text"
            and any("Later body italic note" in r["text"] and r["italic"] for r in op["runs"])
        ]
        self.assertEqual(len(later_italic), 1)

        # Table preserved
        tables = [op for op in ops if op.get("op") == "insert-table"]
        self.assertEqual(len(tables), 1)
        self.assertEqual(tables[0]["table_data"], [["Layer", "Latency"], ["Cloud", "2s"], ["Edge", "10ms"]])
        self.assertTrue(tables[0]["table_header_bold"])

        # Code block, horizontal rule & indented italic blockquote preserved
        code_ops = [op for op in ops if "python3 train.py --episodes 50" in op.get("text", "")]
        self.assertEqual(len(code_ops), 1)
        self.assertIn({"op": "horizontal-rule"}, ops)
        bq_ops = [op for op in ops if op.get("indent_start") == 36 and op.get("indent_end") == 36]
        self.assertEqual(len(bq_ops), 1)
        self.assertTrue(all(r["italic"] for r in bq_ops[0]["runs"]))

        # With spacer_paragraphs=False, zero empty append spacers are emitted
        ops_no_spacer = markdown_to_gdocs_batch(md, spacer_paragraphs=False)
        spacers = [op for op in ops_no_spacer if op.get("op") == "append" and op.get("text") == ""]
        self.assertEqual(spacers, [])

    def test_detect_zero_pt_spacing_single_and_multitab_doc_json(self) -> None:
        zero_doc = {
            "namedStyles": {
                "styles": [
                    {
                        "namedStyleType": "NORMAL_TEXT",
                        "paragraphStyle": {
                            "spaceAbove": {"magnitude": 0, "unit": "PT"},
                            "spaceBelow": {"magnitude": 0, "unit": "PT"},
                        },
                    }
                ]
            }
        }
        spaced_multitab = {
            "tabs": [
                {
                    "tabProperties": {"tabId": "t.0", "title": "Draft"},
                    "documentTab": {
                        "namedStyles": {
                            "styles": [
                                {
                                    "namedStyleType": "NORMAL_TEXT",
                                    "paragraphStyle": {
                                        "spaceBelow": {"magnitude": 8, "unit": "PT"},
                                    },
                                }
                            ]
                        }
                    },
                }
            ]
        }
        self.assertTrue(detect_zero_pt_spacing(zero_doc))
        self.assertFalse(detect_zero_pt_spacing(spaced_multitab))

    def test_cli_export_gdocs_batch_writes_json_file_and_respects_doc_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            draft = Path(tmp) / "draft.md"
            draft.write_text("# Title\n\nFirst para.\n\nSecond para.\n", encoding="utf-8")
            doc_json = Path(tmp) / "doc.json"
            doc_json.write_text(
                json.dumps(
                    {
                        "namedStyles": {
                            "styles": [
                                {
                                    "namedStyleType": "NORMAL_TEXT",
                                    "paragraphStyle": {"spaceBelow": {"magnitude": 10, "unit": "PT"}},
                                }
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            out_batch = Path(tmp) / "batch.json"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(
                    [
                        "export",
                        "gdocs-batch",
                        str(draft),
                        "--doc-json",
                        str(doc_json),
                        "--out",
                        str(out_batch),
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            summary = json.loads(buf.getvalue())
            self.assertTrue(summary["ok"])
            self.assertFalse(summary["spacer_paragraphs"])
            ops = json.loads(out_batch.read_text(encoding="utf-8"))
            self.assertEqual(len(ops), 3)

            # Missing draft returns exit code 2
            err_buf = io.StringIO()
            with redirect_stdout(err_buf):
                rc_missing = cli_main(["export", "gdocs-batch", str(Path(tmp) / "nope.md"), "--json"])
            self.assertEqual(rc_missing, 2)

    def test_pro_review_edge_cases_paren_urls_styled_links_nested_code_and_malformed_spacing(self) -> None:
        runs = parse_inline_runs(
            "Read [Python](https://en.wikipedia.org/wiki/Python_(programming_language)), "
            "[**Google Cloud**](https://cloud.google.com), [`glowworm`](https://example.org), "
            "and **run `pytest` *now***."
        )
        py = [r for r in runs if r["text"] == "Python"]
        self.assertEqual(len(py), 1)
        self.assertEqual(py[0]["url"], "https://en.wikipedia.org/wiki/Python_(programming_language)")
        # Ensure no leaked ')' right after Python
        joined = "".join(r["text"] for r in runs)
        self.assertNotIn("Python)", joined)

        gc = [r for r in runs if r["text"] == "Google Cloud"]
        self.assertEqual(len(gc), 1)
        self.assertTrue(gc[0]["bold"])
        self.assertEqual(gc[0]["url"], "https://cloud.google.com")

        gw = [r for r in runs if r["text"] == "glowworm"]
        self.assertEqual(len(gw), 1)
        self.assertEqual(gw[0]["url"], "https://example.org")
        self.assertNotIn("`", joined)

        now = [r for r in runs if r["text"] == "now"]
        self.assertEqual(len(now), 1)
        self.assertTrue(now[0]["bold"])
        self.assertTrue(now[0]["italic"])

        # Escaped pipe inside Markdown table cell stays inside one cell
        tbl_md = "| Expr | Meaning |\n| --- | --- |\n| `a \\| b` | bitwise or |\n"
        tbl_ops = markdown_to_gdocs_batch(tbl_md, spacer_paragraphs=False)
        self.assertEqual(tbl_ops[0]["table_data"], [["Expr", "Meaning"], ["a | b", "bitwise or"]])

        # Malformed non-dict spaceAbove/spaceBelow never crashes detect_zero_pt_spacing
        malformed = {
            "namedStyles": {
                "styles": [
                    {
                        "namedStyleType": "NORMAL_TEXT",
                        "paragraphStyle": {"spaceAbove": "bad", "spaceBelow": 12},
                    }
                ]
            }
        }
        self.assertTrue(detect_zero_pt_spacing(malformed))


if __name__ == "__main__":
    unittest.main()
