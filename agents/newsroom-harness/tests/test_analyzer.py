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
"""Unit tests for the Glowworm Google Cloud Blog analyzer and CLI."""

import json
from pathlib import Path
import tempfile
import unittest

from glowworm.analyzer import analyze_markdown
from glowworm.cli import main as cli_main
from glowworm.profiles import resolve_voice_profile


EXECUTIVE_SAMPLE_ARTICLE = """# Introducing Gemini for enterprise mission workflows

Millions of people now use Gemini Enterprise across thousands of leading organizations, and we have seen usage grow more than fivefold since launch to 15 billion tokens per minute. Across our enterprise customer base, AI is changing how work gets done, with teams orchestrating multi-step workflows that span their entire organization.

Work now starts with governed orchestration.

Today, we are introducing new agentic workflow capabilities in Gemini Enterprise designed to help your teams move from isolated tasks to governed, end-to-end execution.

Built on our full stack foundation, this release brings together four core pillars:

* **Frontier intelligence across models.** You can route complex reasoning tasks across Gemini 2.5 Pro, partner models from Anthropic, and open models to optimize accuracy and price-performance.
* **Pre-built departmental skills.** Out-of-the-box agent skills help your teams automate procurement reviews and customer triage in minutes rather than hours.
* Connectors to systems of record. Secure connectors link directly to SharePoint, Salesforce, and BigQuery so your enterprise data stays in place without costly migrations.
* Unified governance and security. Built-in identity, granular permissions, and configurable audit logs ensure every agent respects your access controls and sovereignty requirements.

You can also deploy validated agents from more than 100 global systems integrators and independent software vendors directly inside your environment.

## Accelerating operational impact across customer workflows

Leading organizations are already deploying these capabilities in production to transform daily operations:

* **Cymbal Bank**, a fictional regional financial services institution, is streamlining corporate credit analysis with Gemini Enterprise, cutting document review time from 60 minutes to 5 minutes while reducing risk inconsistencies by 60%.
* **Cymbal Industrial** is connecting field technicians to engineering systems of record in place, improving first-time fix rates by 28% across 12,000 connected industrial assets.

Cymbal Telecom is automating network procurement compliance across 14 markets, reducing contract cycle times by 45% while maintaining strict data sovereignty.

"Gemini Enterprise has transformed how my engineering teams collaborate across our core systems of record," said Maria Silva, Chief Information Officer, Cymbal Bank.

## Built for enterprise trust, privacy, and governance

As your organization scales autonomous agents across departments, security and compliance cannot be an afterthought. We designed Gemini Enterprise with defense-in-depth governance from the silicon layer up.

Agents inherit your existing role-based permissions and identity policies automatically, and under Google Cloud's Service Specific Terms your customer data is never used to train our foundation models without your explicit permission. Intelligent model routing and custom TPU infrastructure also help reduce inference cost by up to 40% at enterprise scale.

## Get started today

These new Gemini Enterprise capabilities are available in preview today. Explore our documentation and get started in Google Cloud Console.
"""


BAD_SUBSTACK_DRAFT = """# Introduction

In today's fast-paced world, I want to delve into a paradigm shift that is a total game-changer! My team ran an experiment (C05 vs C19, p = 3.09e-6, McNemar test, d' = 1.98) and the truth was ugly!

uh oh, the models were copying each other's homework like a grumpy people-pleaser on a dating app. It might be argued that we should babysit them.

| Condition | Accuracy |
| --- | --- |
| C01 | 50% |

To summarize, let it rip! 🚀
"""


class TestGlowwormAnalyzer(unittest.TestCase):
    def test_executive_sample_passes_default_profile(self) -> None:
        result = analyze_markdown(EXECUTIVE_SAMPLE_ARTICLE, voice="executive")
        self.assertTrue(
            result.passed,
            msg=f"Expected EXECUTIVE_SAMPLE_ARTICLE to pass, but got issues: {result.issues}",
        )
        self.assertGreaterEqual(result.metrics.bullet_block_ratio, 0.10)
        self.assertLessEqual(result.metrics.bullet_block_ratio, 0.45)
        self.assertGreaterEqual(result.metrics.enterprise_pronouns_per_1k, 12.0)
        self.assertGreaterEqual(result.metrics.trust_pillar_hits, 4)
        self.assertTrue(result.metrics.has_commitment_closing)

    def test_quoted_first_person_is_allowed_in_executive_mode(self) -> None:
        # EXECUTIVE_SAMPLE_ARTICLE contains "how my engineering teams" inside double quotes.
        result = analyze_markdown(EXECUTIVE_SAMPLE_ARTICLE, voice="executive")
        codes = {i.code for i in result.issues}
        self.assertNotIn("FIRST_PERSON_SINGULAR", codes)

    def test_bad_substack_draft_triggers_expected_errors(self) -> None:
        result = analyze_markdown(BAD_SUBSTACK_DRAFT, voice="executive")
        self.assertFalse(result.passed)
        codes = {i.code for i in result.issues}
        self.assertIn("BORING_SUBHEADING", codes)
        self.assertIn("CORPORATE_AI_SLOP", codes)
        self.assertIn("FIRST_PERSON_SINGULAR", codes)
        self.assertIn("EXCLAMATION_MARK", codes)
        self.assertIn("RAW_ACADEMIC_JARGON", codes)
        self.assertIn("INFORMAL_SLANG_OR_SNARK", codes)
        self.assertIn("DIMINISHING_LANGUAGE", codes)
        self.assertIn("WEAK_HEDGE", codes)
        self.assertIn("MARKDOWN_TABLE_NOT_ALLOWED", codes)
        self.assertIn("EMOJI_NOT_ALLOWED", codes)

    def test_technical_profile_allows_tables_and_first_person(self) -> None:
        p = resolve_voice_profile(voice="technical")
        self.assertTrue(p.allow_first_person_singular)
        self.assertTrue(p.allow_markdown_tables)

    def test_custom_mix_and_weights(self) -> None:
        blended = resolve_voice_profile(executive_weight=0.75, technical_weight=0.25)
        self.assertEqual(blended.name, "blend")
        self.assertAlmostEqual(blended.executive_weight, 0.75)
        self.assertAlmostEqual(blended.technical_weight, 0.25)
        self.assertFalse(blended.allow_markdown_tables)

        mixed = resolve_voice_profile(
            mix={"voice_pronouns": "executive", "tables": "technical", "structure": "executive"}
        )
        self.assertEqual(mixed.name, "custom-mix")
        self.assertFalse(mixed.allow_first_person_singular)
        self.assertTrue(mixed.allow_markdown_tables)

    def test_canned_closing_heading_is_flagged(self) -> None:
        for heading in (
            "## Our commitments to you",
            "### Our Commitments To You.",
            "## our  commitments to you:",
            "## Our commitments to your teams",
            "## What we commit to you",
            "### What we commit to robotics teams",
            "## Our promise as you scale",
            "## Our promise to you",
            "## Our promises to you",
            "## Our promises as you scale",
            "## Our promise for enterprise teams",
        ):
            draft = EXECUTIVE_SAMPLE_ARTICLE.replace("## Get started today", heading)
            result = analyze_markdown(draft, voice="executive")
            codes = {i.code for i in result.issues}
            self.assertIn("CANNED_CLOSING_HEADING", codes, msg=heading)
            self.assertFalse(result.passed)

        # Legitimate body headings containing "commitment(s)" must not false-positive
        for allowed_heading in (
            "## How we evaluate commitments in SLA contracts",
            "## Our commitment architecture",
        ):
            draft = EXECUTIVE_SAMPLE_ARTICLE.replace(
                "## Accelerating operational impact across customer workflows",
                allowed_heading,
            )
            result = analyze_markdown(draft, voice="executive")
            codes = {i.code for i in result.issues}
            self.assertNotIn("CANNED_CLOSING_HEADING", codes, msg=allowed_heading)

    def test_all_six_varied_outro_archetypes_pass(self) -> None:
        base_without_outro = EXECUTIVE_SAMPLE_ARTICLE.split("## Get started today")[0].rstrip() + "\n\n"

        # Abrupt ending without Beat 7 must still trigger MISSING_COMMITMENT_CLOSING
        abrupt_result = analyze_markdown(base_without_outro, voice="executive")
        abrupt_codes = {i.code for i in abrupt_result.issues}
        self.assertIn("MISSING_COMMITMENT_CLOSING", abrupt_codes)
        self.assertFalse(abrupt_result.metrics.has_commitment_closing)
        self.assertFalse(abrupt_result.passed)

        outros = [
            # 1. Action / Launch Ramp
            "## Availability and next steps\n\nThese workflow controls are available in preview today across core regions. Start building in Google Cloud Console or review the quickstart guide.\n",
            # 2. Practical First-Steps Playbook
            "## Putting this into practice\n\nStart small with one high-friction approval flow, measure review latency in a staging sandbox, and expand once your security team validates permissions.\n",
            # 3. Looking Ahead / Next Bottleneck (including curly apostrophe "What’s next")
            "## What’s next for enterprise orchestration\n\nOnce single-team workflows stabilize, the next frontier is cross-department policy verification. Follow our roadmap notes in the developer documentation.\n",
            # 4. Decision Framework / Executive Takeaway
            "## The takeaway for engineering leaders\n\nTreat governance as architecture rather than a late checklist: teams that bind identity before scaling automation avoid costly rework. Read the reference guide for full setup details.\n",
            # 5. Minimalist Narrative Callback (No Closing Heading — link-only closing paragraph)
            "With governed orchestration in place, those 15 billion tokens per minute shift from isolated prompts into auditable systems of record. See the [Gemini Enterprise architecture overview](https://cloud.google.com/gemini-enterprise) for details.\n",
            # 6. Open-Stack / Community Invitation
            "## Explore the open stack\n\nEvery connector specification is open for inspection so your teams can adapt workflows without lock-in. Try it in your own stack and join the Google Cloud community labs.\n",
        ]
        for idx, outro in enumerate(outros, start=1):
            draft = base_without_outro + outro
            result = analyze_markdown(draft, voice="executive")
            codes = {i.code for i in result.issues}
            self.assertNotIn("CANNED_CLOSING_HEADING", codes, msg=f"Archetype {idx}: {result.issues}")
            self.assertNotIn("MISSING_COMMITMENT_CLOSING", codes, msg=f"Archetype {idx}: {result.issues}")
            self.assertTrue(result.metrics.has_commitment_closing, msg=f"Archetype {idx}")
            self.assertTrue(result.passed, msg=f"Archetype {idx} failed: {result.issues}")

    def test_cli_exit_codes_and_json_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            good_path = Path(tmpdir) / "good.md"
            bad_path = Path(tmpdir) / "bad.md"
            good_path.write_text(EXECUTIVE_SAMPLE_ARTICLE, encoding="utf-8")
            bad_path.write_text(BAD_SUBSTACK_DRAFT, encoding="utf-8")

            rc_good = cli_main(["lint", str(good_path), "--json"])
            self.assertEqual(rc_good, 0)

            rc_bad = cli_main(["lint", str(bad_path)])
            self.assertEqual(rc_bad, 1)

    def test_wordy_long_sentences_trigger_error_and_concision_warnings(self) -> None:
        # Take the passing sample and inject long multi-clause sentences (> 23w avg),
        # wordy filler, and remove collective "we/our" anchors.
        bloated_para = (
            "In order to protect your enterprise operations on a daily basis, your platform teams "
            "have the ability to monitor every production agent across your organization due to the "
            "fact that unannounced model updates can shift behavior without warning at any moment."
        )
        wordy_draft = (
            "# Monitoring enterprise agents across production fleets\n\n"
            + "\n\n".join([bloated_para] * 10)
            + "\n\n* **Open security governance:** Your teams retain identity permissions, audit logs, and data privacy in place across 15 workflows.\n"
            + "* **Multi-model flexibility:** Your teams connect existing systems of record across 5 regions.\n"
            + "* **Full stack cost control:** Your teams track 20% lower inference spend.\n"
            + "* **Automated checks:** Your teams run 24 checks each day.\n"
            + "* **Fast setup:** Your teams launch in 5 minutes.\n"
            + "* **Clear controls:** Your teams protect 100% of records.\n"
            + "* **Reliable alerts:** Your teams notify reviewers in 2 steps.\n"
            + "* **Open testing:** Your teams verify 8 criteria per call.\n"
            + "* **Team ownership:** Your data stays yours.\n\n"
            + "## Keeping your agent operations dependable\n\n"
            + "Everything is available today so your teams can get started.\n"
        )
        result = analyze_markdown(wordy_draft, voice="executive")
        self.assertFalse(result.passed)
        codes = {i.code for i in result.issues}
        self.assertIn("AVG_SENTENCE_TOO_LONG", codes)
        self.assertIn("LONG_SENTENCE", codes)
        self.assertIn("WORDY_PHRASE", codes)
        self.assertIn("LOW_COLLECTIVE_AUTHORITY", codes)
        self.assertIn("READABILITY_ADVISORY", codes)

    def test_concise_executive_draft_passes_with_zero_warnings(self) -> None:
        concise_draft = """# Detect silent agent persona drift with Gemini 2.5 Pro

Security and engineering teams now rely on autonomous agents to decode software, audit systems, and triage incidents. Yet a recent event showed how quickly that trust can break when a model locks down behind the scenes.

A fixed model version no longer guarantees stable agent behavior tomorrow.

Unannounced updates can flip a cautious model into an overly compliant one. To help you understand agent personas and spot drift early, we built an open personality test powered by our Gemini 2.5 Pro model on Google Cloud Run.

## Five capabilities for continuous persona visibility

We built this workflow as an open base for daily agent checks:

* **Open-ended scenarios.** Agents write short paragraphs across 15 realistic tasks instead of multiple-choice tests.
* **Single-pass scoring.** Our scoring model grades all answers in one pass while generating zero text tokens.
* OCEAN persona profiles. Each run scores 5 traits from 0 to 4 across 32 persona types.
* Hooks for daily alerts. Released under Apache 2.0, the tool lets teams add daily checks and alert engineers.

A built-in container lets you host tests and logs inside Google Cloud Run so deployment stays repeatable across environments.

## Catching persona shifts before attackers exploit them

Relying on a fixed version assumes identical behavior every day. Put a three-step loop around your agents to catch silent updates early.

Run the 15-prompt check every 24 hours so shifts show up fast. When scores leave your baseline, notify engineers immediately so they can wrap the endpoint in a guardrail or switch to another model family.

Setup takes about 5 minutes with a fast model like Gemini 2.5 Flash, and your agents can edit the source code to fit your needs.

## Open multi-model checks and Google Cloud security

Our protocol avoids vendor lock-in across Gemini, Anthropic Claude, GPT, and open models, plugging into existing systems of record in place without data migrations.

Pipelines score via 1 API call or stage UI tests in 2 HTTP requests. Our container runs as a non-root user on port 8080 with Cloud IAM permissions and audit logs, and under Google Cloud and paid Gemini API terms your customer data stays private.

## Starting small before scaling

Your AI pipelines are only as reliable as the personas inside them. Start with one staging agent and run a 24-hour baseline check today using our open repository and Google Cloud Run documentation.
"""
        result = analyze_markdown(concise_draft, voice="executive")
        self.assertTrue(result.passed, msg=f"Unexpected errors: {result.issues}")
        self.assertEqual(result.issues, [], msg=f"Expected zero warnings/errors, got: {result.issues}")
        self.assertLessEqual(result.metrics.fk_grade, 13.5)
        self.assertLessEqual(result.metrics.avg_sentence_words, 20.0)

    def test_executive_soft_max_words_allows_expanded_draft_and_warns_above_1400(self) -> None:
        from glowworm.profiles import EXECUTIVE_PROFILE

        self.assertEqual(EXECUTIVE_PROFILE.soft_max_words, 1400)

        para = (
            "Engineering teams connect existing systems of record in place without costly migrations. "
            "Our unified governance model keeps permissions, audit logs, and pricing predictable across regions."
        )
        # 1200-word expanded draft should NOT trigger VERBOSE_DRAFT
        expanded_1200 = "\n\n".join(
            ["# Expanded architecture guide", "## Scaling enterprise workflows"] + [para] * 45
        )
        res_1200 = analyze_markdown(expanded_1200, voice="executive")
        self.assertGreater(res_1200.metrics.total_words, 1050)
        self.assertLessEqual(res_1200.metrics.total_words, 1400)
        self.assertNotIn("VERBOSE_DRAFT", {i.code for i in res_1200.issues})

        # >1400-word draft SHOULD still trigger VERBOSE_DRAFT warning
        bloated_1500 = "\n\n".join(
            ["# Expanded architecture guide", "## Scaling enterprise workflows"] + [para] * 60
        )
        res_1500 = analyze_markdown(bloated_1500, voice="executive")
        self.assertGreater(res_1500.metrics.total_words, 1400)
        verbose_issues = [i for i in res_1500.issues if i.code == "VERBOSE_DRAFT"]
        self.assertEqual(len(verbose_issues), 1)
        self.assertEqual(verbose_issues[0].severity, "warning")

    def test_executive_and_technical_bullet_discipline_and_no_forced_bold_leads(self) -> None:
        from glowworm.profiles import CLOUD_TECHNICAL_PROFILE, EXECUTIVE_PROFILE

        self.assertEqual(EXECUTIVE_PROFILE.min_bullet_block_ratio, 0.10)
        self.assertEqual(EXECUTIVE_PROFILE.max_bullet_block_ratio, 0.45)
        self.assertEqual(EXECUTIVE_PROFILE.min_bold_lead_bullet_ratio, 0.0)
        self.assertEqual(CLOUD_TECHNICAL_PROFILE.max_bullet_block_ratio, 0.45)

        # Prose-majority executive article using 'Intro. Deep dive' and '**Intro.** Deep dive' bullets (0 bold-colon leads!)
        balanced_draft = """# Scaling governed robotics pipelines without runaway compute spend

Engineering teams building physical AI models face an immediate bottleneck before hardware ever moves. Simulation sweeps burn through GPU quotas long before a policy stabilizes across real edge cases.

Training reliable agents now starts with disciplined data generation.

We designed a reference workflow on Google Cloud so your teams can generate synthetic demonstrations, verify policy reliability, and control compute bills in one governed loop.

## Separating architecture layers cleanly

Instead of wrapping every stage in one monolithic script, split planning, simulation, and export across distinct services:

* **Cloud planning models.** Frontier models decompose multi-step physical tasks into verifiable sub-goals without retraining motor controllers.
* Deterministic rollout verification. Automated checks filter failed trajectories before they pollute fine-tuning datasets.
* Edge runtime export. Compact distilled checkpoints run inside tight millisecond loops on local device hardware.

Keeping these boundaries explicit helps your engineers swap model families or simulation engines without rewriting downstream governance checks. Teams plug existing object storage and experiment trackers in place rather than migrating historical telemetry across new warehouses.

## Keeping governance and costs predictable

Security and budget discipline belong in the default deployment blueprint rather than a late audit checklist. Your teams enforce role-based access controls through Cloud IAM, keep private training traces inside regional buckets, and turn on Data Access audit logs where compliance requires full read traceability.

For burst simulation sweeps, Spot VMs cut compute costs by up to 91% compared to standard on-demand instances when paired with automatic checkpointing. Billing budgets and alerts cap experimental spend before runaway training jobs surprise finance teams.

## Starting small before scaling

Start by running a single 10-episode synthetic validation loop in a staging project, then measure policy lift before expanding cluster quotas. Explore the [Google Cloud architecture guide](https://cloud.google.com/architecture) to adapt the blueprint to your stack today.
"""
        result = analyze_markdown(balanced_draft, voice="executive")
        self.assertTrue(result.passed, msg=f"Unexpected errors: {result.issues}")
        codes = {i.code for i in result.issues}
        self.assertNotIn("LOW_STRUCTURED_BULLETS", codes)
        self.assertNotIn("LOW_BOLD_LEAD_BULLETS", codes)
        self.assertNotIn("BULLET_OVERUSE", codes)
        self.assertNotIn("BOLD_COLON_LEAD_OVERUSE", codes)
        self.assertGreaterEqual(result.metrics.bullet_block_ratio, 0.10)
        self.assertLessEqual(result.metrics.bullet_block_ratio, 0.45)

    def test_proportional_beat6_governance_requires_two_trust_pillars(self) -> None:
        from glowworm.profiles import EXECUTIVE_PROFILE

        self.assertEqual(EXECUTIVE_PROFILE.min_trust_pillar_hits, 2)

        # Hands-on executive blueprint with 2 proportional trust/cost pillars (cost + open) passes cleanly
        proportional_draft = """# Training tabletop robot policies inside simulation first

Robotics developers face an immediate cost wall when testing untrained policies on real arms. Random exploration breaks hardware before a model completes a single grasp, turning early experiments into a slow cycle of recalibration and replacement parts.

Training reliable agents now starts inside a virtual twin.

We built an open simulation workflow so your teams can iterate rapidly on repeatable tasks before touching physical kits. By moving early trials into deterministic physics environments, your engineers catch failure modes early and keep iteration loops fast.

## Separating planning from motor control

Instead of running one massive loop on local hardware, split the workload cleanly across three stages so every layer stays easy to debug and replace:

* **Cloud task planning.** High-level reasoning splits delicate assembly steps into repeatable sub-goals without retraining low-level joint controllers.
* Local edge inference. Compact distilled checkpoints keep motor control loops inside strict millisecond budgets on tabletop hardware.
* Automated replay filtering. Only verified virtual wins enter your fine-tuning dataset, cutting noise from failed rollouts.

Using Spot instances cuts burst compute cost by up to 91% compared to standard on-demand pricing, and setting a monthly billing alert keeps experimental sweeps predictable across engineering squads.

## Starting small before scaling

Start with 10 simulated trials in one staging workspace before booking larger GPU runs. Measure policy lift on a fixed baseline first, then expand training episodes once grasp reliability stabilizes. Explore the [reference architecture guide](https://cloud.google.com/architecture) to try the workflow today.
"""
        res = analyze_markdown(proportional_draft, voice="executive")
        self.assertGreaterEqual(res.metrics.total_words, 180)
        self.assertGreaterEqual(res.metrics.trust_pillar_hits, 2)
        self.assertLess(res.metrics.trust_pillar_hits, 4)
        self.assertNotIn("MISSING_TRUST_GOVERNANCE_PILLAR", {i.code for i in res.issues})

        # Only 1 trust pillar still fails MISSING_TRUST_GOVERNANCE_PILLAR
        thin_draft = proportional_draft.replace("open simulation", "virtual simulation")
        res_thin = analyze_markdown(thin_draft, voice="executive")
        self.assertLess(res_thin.metrics.trust_pillar_hits, 2)
        self.assertIn("MISSING_TRUST_GOVERNANCE_PILLAR", {i.code for i in res_thin.issues})

    def test_pipeless_markdown_tables_detected_and_hr_not_misclassified(self) -> None:
        from glowworm.analyzer import _parse_markdown_blocks

        pipeless = (
            "# Benchmark overview\n\n"
            "Condition | Accuracy\n"
            "--- | ---\n"
            "C01 | 50%\n"
            "C02 | 75%\n\n"
            "Follow-up paragraph.\n"
        )
        blocks, table_lines = _parse_markdown_blocks(pipeless)
        self.assertEqual(table_lines, [3, 4, 5, 6])
        paras = [b for b in blocks if b[1] == "paragraph"]
        self.assertEqual([p[3] for p in paras], ["Follow-up paragraph."])

        res_exec = analyze_markdown(pipeless, voice="executive")
        self.assertIn("MARKDOWN_TABLE_NOT_ALLOWED", {i.code for i in res_exec.issues})

        # A line containing '|' followed by a bare '---' HR must NOT be treated as a table
        not_a_table = "# Overview\n\nThroughput | Latency summary\n---\n\nNext paragraph.\n"
        blocks_hr, table_lines_hr = _parse_markdown_blocks(not_a_table)
        self.assertEqual(table_lines_hr, [])
        self.assertEqual(len([b for b in blocks_hr if b[1] == "paragraph"]), 2)

    def test_bullet_continuation_requires_indentation_while_preserving_lone_markers(self) -> None:
        from glowworm.analyzer import _parse_markdown_blocks

        md = (
            "# List parsing\n\n"
            "* First item\n"
            "  indented continuation line.\n"
            "* Second item\n"
            "Unindented paragraph right after bullet.\n"
            "-\n"
            "Lone marker bullet body.\n"
        )
        blocks, _ = _parse_markdown_blocks(md)
        bullets = [b for b in blocks if b[1] == "bullet"]
        paras = [b for b in blocks if b[1] == "paragraph"]
        self.assertEqual(
            [b[3] for b in bullets],
            [
                "First item indented continuation line.",
                "Second item",
                "Lone marker bullet body.",
            ],
        )
        self.assertEqual([p[3] for p in paras], ["Unindented paragraph right after bullet."])

    def test_diminishing_language_exempts_direct_quotes_but_blocks_unquoted_prose(self) -> None:
        quoted_draft = EXECUTIVE_SAMPLE_ARTICLE.replace(
            '"Gemini Enterprise has transformed how my engineering teams collaborate across our core systems of record,"',
            '"We did our homework before choosing Gemini Enterprise across our core systems of record,"',
        )
        res_quoted = analyze_markdown(quoted_draft, voice="executive")
        self.assertNotIn("DIMINISHING_LANGUAGE", {i.code for i in res_quoted.issues})

        unquoted_draft = EXECUTIVE_SAMPLE_ARTICLE + "\nOur engineers did their homework on benchmarks.\n"
        res_unquoted = analyze_markdown(unquoted_draft, voice="executive")
        self.assertIn("DIMINISHING_LANGUAGE", {i.code for i in res_unquoted.issues})


if __name__ == "__main__":
    unittest.main()
