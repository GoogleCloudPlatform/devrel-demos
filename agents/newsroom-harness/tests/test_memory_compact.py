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
"""Tests for deterministic Glowworm memory compaction (glowworm.memory_compact & CLI)."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

from glowworm.cli import main as cli_main
from glowworm.critic import CriticHistory, CriticRound, load_critic_history, save_critic_history
from glowworm.cuts import (
    BaseVoiceConfig,
    add_cut,
    evaluate_ledger,
    ingest_source,
    init_ledger,
    load_ledger,
    save_ledger,
)
from glowworm.evolution import mine_rule_candidates
from glowworm.memory_compact import compact_memory
from glowworm.newsroom import NEWSROOM_SESSION_FILENAME


def _seed_article(
    memory_dir: Path,
    article_id: str,
    *,
    mtime: float,
    num_rounds: int = 2,
    num_warnings: int = 8,
) -> tuple[Path, Path]:
    ledger, ledger_path = init_ledger(
        article_id,
        base_voice=BaseVoiceConfig(voice="executive"),
        memory_dir=memory_dir,
    )
    paras = [
        f"Paragraph {i}: Production robotics teams run synthetic simulations on cloud GPUs to validate edge policies safely."
        for i in range(15)
    ]
    raw_doc = "\n\n".join(paras)
    ingest_source(ledger, f"gdoc://doc-{article_id}/t.0", raw_doc, role="root_draft")
    add_cut(
        ledger,
        kind="voice_anchor",
        authority="author_directive",
        payload={
            "text": paras[0],
            "why": "Keep sharp opening hook.",
            "preserve_terms": ["synthetic simulations"],
        },
        source_uri=f"gdoc://doc-{article_id}/t.0",
        excerpt=paras[0],
    )
    add_cut(
        ledger,
        kind="rule",
        authority="publisher_policy",
        payload={
            "instruction": "Avoid hype.",
            "must_avoid": ["magic"],
            "must_include": [],
        },
    )
    save_ledger(ledger, memory_dir=memory_dir)

    hist = CriticHistory.new(article_id)
    for r in range(1, num_rounds + 1):
        warnings = [
            {
                "gate": "gate_4_proof_and_ecosystem",
                "severity": "warning",
                "issue": f"Warning {w} in round {r}: " + ("verbose technical detail " * 12),
                "fix": f"Apply surgical polish {w}: " + ("specific rewrite advice " * 10),
                "excerpt": "Excerpt text " * 18,
            }
            for w in range(num_warnings)
        ]
        errors = (
            [
                {
                    "gate": "gate_5_trust_and_close",
                    "severity": "error",
                    "issue": "Missing e-stop safeguard in deployment step.",
                    "fix": "Require a hardware emergency stop.",
                    "excerpt": "edge export",
                }
            ]
            if r == 1 and num_rounds > 1
            else []
        )
        score = 82 if r < num_rounds else 91
        hist.rounds.append(
            CriticRound(
                iteration=r,
                recorded_at=f"2026-12-0{r}T12:00:00Z",
                draft_sha256=(f"{r:02x}" * 32),
                builder_model="gemini-4-neon-medium",
                critic_model="Tech: opus-5.5-high | Writing: hydrogen-l-tf-high",
                cross_family=True,
                lint_passed=True,
                trust_score={
                    "score": 96,
                    "raw_score": 96,
                    "grade": "A+",
                    "passing_grade": "B+",
                    "passing_score": 87,
                    "passed": True,
                    "hard_fail_codes": [],
                    "grade_cap": None,
                    "category_deductions": {
                        "trust_integrity": 0,
                        "tone_hygiene": 0,
                        "voice_and_authority": 0,
                        "structure_and_scannability": 0,
                        "concision_and_craft": 4,
                    },
                },
                writing_score={
                    "score": score,
                    "raw_score": score,
                    "grade": "A-" if score >= 90 else "B-",
                    "passing_grade": "B+",
                    "passing_score": 87,
                    "passed": score >= 87,
                    "failed_gates": [],
                    "grade_cap": None,
                    "gate_scores": {
                        "gate_1_hook_and_thesis": 18,
                        "gate_2_structure_and_scannability": 18,
                        "gate_3_voice_and_concision": 18,
                        "gate_4_proof_and_ecosystem": 18,
                        "gate_5_trust_and_close": 19 if score >= 90 else 10,
                    },
                },
                publish_ready=score >= 87,
                escalate_to_human=False,
                blocking_findings=[*errors, *warnings],
                summary=("Detailed multi-paragraph critic summary sentence. " * 20).strip(),
                chair_mode="dual",
                tech_critic_model="opus-5.5-high",
                writing_critic_model="hydrogen-l-tf-high",
                tech_chair_score=37 if score >= 90 else 28,
                writing_chair_score=54,
            )
        )
    critic_path = save_critic_history(hist, memory_dir=memory_dir)

    os.utime(ledger_path, (mtime, mtime))
    os.utime(critic_path, (mtime, mtime))
    return ledger_path, critic_path


class MemoryCompactTests(unittest.TestCase):
    def test_compact_memory_protects_current_active_session_and_latest_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "memory"
            mem.mkdir()

            old_cuts, old_critic = _seed_article(mem, "old-post-a", mtime=1_700_000_100.0)
            old_cuts_b, old_critic_b = _seed_article(mem, "old-post-b", mtime=1_700_000_200.0)
            explicit_cuts, explicit_critic = _seed_article(mem, "explicit-active", mtime=1_700_000_300.0)
            session_cuts, session_critic = _seed_article(mem, "session-active", mtime=1_700_000_400.0)
            latest_cuts, latest_critic = _seed_article(mem, "latest-project", mtime=1_700_000_900.0)

            (mem / NEWSROOM_SESSION_FILENAME).write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "active": True,
                        "stepped_out": False,
                        "article_id": "session-active",
                        "voice": "executive",
                        "station": 3,
                    }
                ),
                encoding="utf-8",
            )

            before_explicit = (explicit_cuts.read_bytes(), explicit_critic.read_bytes())
            before_session = (session_cuts.read_bytes(), session_critic.read_bytes())
            before_latest = (latest_cuts.read_bytes(), latest_critic.read_bytes())
            old_a_size_before = old_cuts.stat().st_size + old_critic.stat().st_size

            res = compact_memory(memory_dir=mem, exclude_article_ids=["explicit-active"])
            self.assertTrue(res.ok)
            self.assertEqual(res.compacted_projects, 2)
            self.assertEqual(set(res.compacted_article_ids), {"old-post-a", "old-post-b"})
            self.assertGreater(res.bytes_saved, 0)
            self.assertFalse(res.already_clean)
            self.assertIn("explicit-active", res.protected_article_ids)
            self.assertIn("session-active", res.protected_article_ids)
            self.assertIn("latest-project", res.protected_article_ids)

            # Protected projects are byte-for-byte untouched
            self.assertEqual((explicit_cuts.read_bytes(), explicit_critic.read_bytes()), before_explicit)
            self.assertEqual((session_cuts.read_bytes(), session_critic.read_bytes()), before_session)
            self.assertEqual((latest_cuts.read_bytes(), latest_critic.read_bytes()), before_latest)

            # Compacted older projects shrank substantially and preserved original mtime
            old_a_size_after = old_cuts.stat().st_size + old_critic.stat().st_size
            self.assertLess(old_a_size_after, old_a_size_before * 0.4)
            self.assertAlmostEqual(old_cuts.stat().st_mtime, 1_700_000_100.0, delta=2.0)
            self.assertAlmostEqual(old_critic.stat().st_mtime, 1_700_000_100.0, delta=2.0)

            # Compacted ledgers still load cleanly with zero false staleness
            loaded_old = load_ledger("old-post-a", memory_dir=mem)
            ev = evaluate_ledger(loaded_old)
            self.assertEqual(len(ev.stale), 0)
            self.assertEqual(len(ev.binding), 2)

            # Compacted critic history still loads cleanly and preserves winning round
            loaded_hist = load_critic_history("old-post-a", memory_dir=mem)
            self.assertEqual(len(loaded_hist.rounds), 1)
            self.assertEqual(loaded_hist.rounds[0].writing_score["score"], 91)
            self.assertEqual(loaded_hist.rounds[0].tech_chair_score, 37)
            self.assertEqual(loaded_hist.rounds[0].writing_chair_score, 54)

            # evolve mine still works cleanly across compacted + uncompacted memory
            mining = mine_rule_candidates(memory_dir=mem, min_articles=2)
            self.assertEqual(mining.scanned_ledgers, 5)
            self.assertEqual(mining.scanned_critic_histories, 5)
            self.assertTrue(any(h.kind == "banned_term" and h.value == "magic" for h in mining.hypotheses))

            # Second run is strictly idempotent
            res2 = compact_memory(memory_dir=mem, exclude_article_ids=["explicit-active"])
            self.assertEqual(res2.compacted_projects, 0)
            self.assertEqual(res2.bytes_saved, 0)
            self.assertTrue(res2.already_clean)

    def test_compact_memory_skips_symlinks_and_corrupt_files_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = root / "memory"
            mem.mkdir()

            outside = root / "outside.json"
            outside.write_text('{"secret": true}\n', encoding="utf-8")

            _seed_article(mem, "valid-old", mtime=1_700_000_100.0)
            _seed_article(mem, "valid-current", mtime=1_700_000_900.0)

            sym_cuts = mem / "symlinked-old.cuts.json"
            sym_cuts.symlink_to(outside)
            corrupt_critic = mem / "broken-old.critic.json"
            corrupt_critic.write_text("{not valid json", encoding="utf-8")
            # Even with the newest mtime, a corrupt file must not steal keep_latest from valid-current
            os.utime(corrupt_critic, (1_700_001_500.0, 1_700_001_500.0))

            res = compact_memory(memory_dir=mem)
            self.assertTrue(res.ok)
            self.assertEqual(res.compacted_article_ids, ["valid-old"])
            self.assertIn("valid-current", res.protected_article_ids)
            self.assertNotIn("broken-old", res.protected_article_ids)
            self.assertEqual(outside.read_text(encoding="utf-8"), '{"secret": true}\n')
            self.assertTrue(any("symlink" in w.lower() for w in res.warnings))
            self.assertTrue(any("broken-old" in w for w in res.warnings))

    def test_compact_memory_cli_dry_run_and_execute(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = Path(tmp) / "memory"
            mem.mkdir()
            old_cuts, old_critic = _seed_article(mem, "cli-old", mtime=1_700_000_100.0)
            cur_cuts, cur_critic = _seed_article(mem, "cli-current", mtime=1_700_000_900.0)
            old_bytes_before = old_cuts.read_bytes()

            buf_dry = io.StringIO()
            with redirect_stdout(buf_dry):
                rc_dry = cli_main(["memory", "compact", "--memory-dir", str(mem), "--dry-run", "--json"])
            self.assertEqual(rc_dry, 0)
            dry_data = json.loads(buf_dry.getvalue())
            self.assertTrue(dry_data["ok"])
            self.assertTrue(dry_data["dry_run"])
            self.assertEqual(dry_data["compacted_projects"], 1)
            self.assertGreater(dry_data["bytes_saved"], 0)
            # Dry run leaves files untouched
            self.assertEqual(old_cuts.read_bytes(), old_bytes_before)

            buf_run = io.StringIO()
            with redirect_stdout(buf_run):
                rc_run = cli_main(
                    ["memory", "compact", "--memory-dir", str(mem), "--exclude", "cli-current", "--json"]
                )
            self.assertEqual(rc_run, 0)
            run_data = json.loads(buf_run.getvalue())
            self.assertFalse(run_data["dry_run"])
            self.assertEqual(run_data["compacted_article_ids"], ["cli-old"])
            self.assertIn("cli-current", run_data["protected_article_ids"])
            self.assertLess(old_cuts.stat().st_size, len(old_bytes_before))
            self.assertTrue(cur_cuts.exists() and cur_critic.exists())


if __name__ == "__main__":
    unittest.main()
