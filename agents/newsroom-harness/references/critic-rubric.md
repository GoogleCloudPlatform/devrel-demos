# Glowworm 5-Gate Editorial Critic Rubric (Voice-Aware & Two-Chair Desk)

Use this rubric in **writer-blind** critic worker(s) **after** deterministic `glowworm lint` passes with **Trust Score ≥ 87 (B+)** and zero errors.

Always check `lint_summary.metrics.voice_profile` (`executive`, `technical`, or `blend`) and `verdict_schema.chair` (`combined`, `technical`, or `writing`) in the Critic Packet and follow the matching scope below:

## Two-Chair Parallel Desk Ownership (`verdict_schema.chair`)

- **`chair: "technical"` — Chair 1: Technical & Sourcing Verifier (`40 pts` — Gates 4 & 5 ONLY):**
  - **Owns:** `gate_4_proof_and_ecosystem` (`0–20`) and `gate_5_trust_and_close` (`0–20` — focusing on technical accuracy of governance/audit defaults, pricing/Spot mechanics, physical/operational safety guardrails, terms accuracy, and concrete factual availability/next steps).
  - **Explicitly forbidden from:** Grading Gates 1–3, policing prose rhythm, rewriting author voice, or suggesting narrative reshuffles.
- **`chair: "writing"` — Chair 2: Human-Grade Writing Editor (`60 pts` — Gates 1, 2 & 3 ONLY):**
  - **Owns:** `gate_1_hook_and_thesis` (`0–20`), `gate_2_structure_and_scannability` (`0–20` — including Beat 7 outro fit and non-formulaic closing craft), and `gate_3_voice_and_concision` (`0–20` — including preserving `voice_anchors` Author DNA and killing AI/corporate brochure-speak).
  - **Explicitly forbidden from:** Grading Gates 4–5, inventing technical claims or new metrics, or second-guessing verified architecture/pricing.
- **`chair: "combined"` — Single Combined Critic (`100 pts` — all 5 gates):** Grades all 5 canonical gates (`gate_1` through `gate_5`) in one verdict.

## Scoring Scale & Passing Contract (`glowworm critic grade`)

- **5 Canonical Gates × 20 points each = 100 points total.**
  - **`19–20` (Exemplary / A+ Bar):** Zero errors; every technical mechanism, default vs. opt-in control, qualifier, voice anchor, and primary-source link is accurate and crisp for the target reader. **Do not cap a zero-error gate at `18/20` solely over optional edge-case footnotes or exhaustive caveats.**
  - **`18` (Strong / Publish-Ready):** Concrete, crisp, well-grounded; 1–2 genuine non-blocking polish notes.
  - **`16–17` (Solid / Meets Bar):** Meets flagship editorial quality standard with 1–2 minor polish items.
  - **`14–15` (Borderline / Needs Targeted Fix):** Real structural, proof, or accuracy gap that should be fixed before publishing.
  - **`0–13` (Hard-Fail):** Below standard on this gate; blocks publishing and deterministically caps `WritingScore` at **`79 / 100` (`C+`)**.
- **Overall Passing Floor:** **`>= 87 / 100` (`B+`)** — identical to the deterministic `TrustScore` floor.
- **Anti-Churn Calibration Rule:** Distinguish substantive flaws (`severity: "error"` — factual errors, default-behavior overclaims, unresolved placeholders, missing primary-source proof, severe cross-section repetition, voice violations) from optional polish (`severity: "warning"`). **Do not dock a structurally solid gate below `17/20` solely for minor stylistic preferences.** Do not penalize a hands-on guide, blueprint, or research walkthrough for lacking external customer logos or deployments when none exist in the source material.
- **Evidence Requirement:** Every passing gate must cite at least one verbatim excerpt from `draft_text` in `evidence_quotes`.
- **Combined Publish Gate:** `publish_ready = lint_passed and trust_score.passed and writing_score.passed`.

---

## Gate 1 (`gate_1_hook_and_thesis`): Opening Hook & Thesis Clarity (Beat 1)
- **Criteria (`0–20`):**
  - In `executive` mode: opens with concrete enterprise urgency, operational cost/risk, or grounded industry/research scale in the first 2 paragraphs, followed by a crisp 1-sentence pivot paragraph framing the architectural shift. *(For hands-on guides or research blueprints without external customer launches, concrete operational friction plus sourced paper/workflow context satisfies this gate—never demand fabricated enterprise adoption numbers.)*
  - In `technical` mode: opens directly with a concrete engineering failure mode, constraint, or surprising empirical observation (per `references/technical-arc.md`) rather than keynote marketing copy.
  - Clearly states what is being built, launched, or explained and why it matters today.
- **Hard-Fail (`< 14`):** Starts with generic AI clichés (*"In today's fast-paced world..."*), irrelevant fluff, or buried thesis statements.

---

## Gate 2 (`gate_2_structure_and_scannability`): Architectural Scannability, Cadence & Non-Repetition (Beats 2 & 3)
- **Criteria (`0–20`):**
  - Keeps prose as the majority of the post: in `executive` mode, uses concise, purposeful bullets (`10%–45%` of body blocks — some bullets are great, too many read like a slide deck); in `technical` mode, favors connected explanatory prose (`0%–45%` bullets) and permits Markdown tables and fenced code/prompt blocks where genuinely clarifying.
  - Varies item and paragraph lead-ins naturally instead of repeating `**intro:** explanation` over and over (`<= 3` bold-colon leads per article; rewards natural alternatives like `**Intro.** Deep dive...`, `Intro. Deep dive...`, and connected prose paragraphs).
  - Keeps paragraphs concise (`22–58` words average in `executive`, `<= 115` max) with short 1-sentence bridge paragraphs.
  - Uses outcome-oriented subheadings rather than academic labels (`Introduction`, `Methodology`, `Conclusion`).
  - Introduces each example, pipeline stage, technical spec, and key metric once rather than restating the same workflow across multiple sections. *(Do not penalize a substantive `1,000–1,400`-word executive post for completeness when added sections deliver distinct architectural depth or verified proof rather than repetition.)*
- **Hard-Fail (`< 14`):** Dense walls of text, unresolved template placeholders, Markdown tables in `executive` mode, or bloated cross-section repetition.

---

## Gate 3 (`gate_3_voice_and_concision`): Voice Integrity, Human Rhythm & Anti-AI Craft (Zero Slop)
- **Criteria (`0–20`):**
  - **Voice alignment:** In `executive` mode, uses collective organizational authority (`we`, `our` — at least `3` occurrences) paired with direct customer address (`you`, `your`) and **zero** unquoted first-person singular (`I`, `my`, `me`). In `technical` mode, allows grounded practitioner first-person (`I`/`we`) paired with direct engineering clarity (see `references/technical-arc.md`).
  - **Concise, direct wording:** Keeps sentences crisp (`avg <= 23w` exec / `<= 24w` tech), plain, and free of padded filler, brochure slogans, Substack snark, bias, diminishing metaphors, or raw academic notation (`p = ...`, `C01–C19`, `McNemar`).
  - **Human rhythm & burstiness (anti-metronome / anti-slide-deck):** Varies sentence lengths naturally—mixing short, punchy 3–8 word claims with fuller causal explanations—rather than marching in monotonous 16–20 word AI pacing or turning the essay into an escaped slide deck of endless bullet lists.
  - **Authentic perspective & protected Author DNA (`voice_anchors`):** Preserves real engineering trade-offs, operational friction (setup gotchas, exact failure modes, honest anti-hype verdicts), a concrete point of view, and any pinned `voice_anchors` in `cuts_brief` (never ask to sanitize an author's protected voice anchor into generic corporate prose). Rejects hollow universal truisms disguised as insight, over-symmetrical rule-of-three triplets (`X, Y, and Z`), unattributed scare quotes (`"smart"`, `"just works"`), stacked transition crutches (`Moreover,`, `Furthermore,`), em-dash pileups, and formulaic contrastive reversals (`"It isn't X; it's Y"`).
- **Hard-Fail (`< 14`):** Any lapse into informal blogger snark, unauthorized first-person diary voice in `executive` mode, missing collective `"we / our"` authority in `executive` mode, raw academic test notation, or unmistakable unedited AI boilerplate (sterile "too clean" polish packed with hollow truisms, metronomic cadence, or stacked syntactic crutches).

---

## Gate 4 (`gate_4_proof_and_ecosystem`): Grounded Proof, Technical Accuracy & Open Ecosystem (Beats 4 & 5)
- **Criteria (`0–20`):**
  - Grounds capabilities in concrete, verified numbers from the source draft, `cuts_brief`, or ingested reputable primary sources (`reference` / `research_notes` — official docs, peer-reviewed papers, public data troves, or published announcements). Never permits fabricating customer names, quotes, or numbers absent from sources.
  - Clearly distinguishes measured results from configuration targets or blueprint parameters; confirms external benchmarks actually apply to the article's described runtime/stack; verifies external claims carry inline links matching their upstream source URLs; preserves every mandatory caveat, billing/tier qualifier, and verbatim quote from `cuts_brief`; distinguishes default built-in behavior from opt-in or user-configured controls accurately.
  - Weaves platform products and open ecosystem interoperability organically as concrete architectural mechanisms solving the problem (connecting to existing systems *in place*, multi-model flexibility, or partner ecosystem fit)—never as detached marketing brochure copy.
- **Hard-Fail (`< 14`):** Purely abstract claims with no verified proof points when primary sources exist, fabricated customer metrics, erased qualifiers, inaccurate API/default-behavior claims, or missing ecosystem context.

---

## Gate 5 (`gate_5_trust_and_close`): Trust Foundation & Practical Close (Beats 6 & 7)
- **Criteria (`0–20`):**
  - In `executive` mode: scales governance proportionally to the article — full identity/audit/sovereignty/cost coverage for enterprise or regulated launches, or the 1–2 relevant controls (such as cost discipline and data ownership) for hands-on blueprints without forcing a compliance brochure — accurately distinguishes default vs. opt-in controls, cites actual vendor service terms rather than vague slogans (verify the public terms URL and plain commitment; do **not** invent or nitpick internal legal subsection titles from memory unless quoted verbatim in a verified source), and ends with a crisp Beat 7 outro matched to the article (Action/Launch Ramp, Practical First-Steps Playbook, Looking Ahead, Decision Framework/Takeaway, Minimalist Narrative Callback with no closing heading, or Open-Stack/Community Invitation — never formulaic *"What we commit to..."* / *"Our commitments to..."* / *"Our promise..."* pledge boilerplate).
  - In `technical` mode: covers realistic operational trade-offs, security/cost guardrails relevant to the build, and a clean practical takeaway or repo/guide next step without forcing corporate keynote boilerplate.
- **Hard-Fail (`< 14`):** Abrupt ending, overstating opt-in security defaults as automatic, omission of core governance/trust pillars in `executive` mode, or formulaic *"Our commitments to..."* / *"What we commit to..."* / *"Our promise..."* closing boilerplate.

---

## Required JSON Verdict Schema

Return **ONLY** valid JSON matching `verdict_schema` in your Critic Packet (no preamble or extra prose).
- In **`chair: "combined"`** mode: include all 5 keys in `gates`.
- In **`chair: "technical"`** mode: include **ONLY** `gate_4_proof_and_ecosystem` and `gate_5_trust_and_close` in `gates` (and only those gates in `blocking_findings`).
- In **`chair: "writing"`** mode: include **ONLY** `gate_1_hook_and_thesis`, `gate_2_structure_and_scannability`, and `gate_3_voice_and_concision` in `gates` (and only those gates in `blocking_findings`).

```json
{
  "draft_sha256": "<exact draft_sha256 from the Critic Packet>",
  "critic_model": "<model identifier grading this draft>",
  "gates": {
    "gate_1_hook_and_thesis": {
      "score": 18,
      "status": "pass",
      "rationale": "Concrete opening momentum and crisp 1-sentence thesis pivot.",
      "evidence_quotes": ["<exact excerpt from draft_text>"]
    },
    "gate_2_structure_and_scannability": {
      "score": 18,
      "status": "pass",
      "rationale": "Prose-majority structure with varied-lead bullets and zero cross-section repetition.",
      "evidence_quotes": ["<exact excerpt from draft_text>"]
    },
    "gate_3_voice_and_concision": {
      "score": 18,
      "status": "pass",
      "rationale": "Balanced we/our + you/your authority with crisp sentences.",
      "evidence_quotes": ["<exact excerpt from draft_text>"]
    },
    "gate_4_proof_and_ecosystem": {
      "score": 18,
      "status": "pass",
      "rationale": "All metrics grounded with qualifiers intact and clear multi-model framing.",
      "evidence_quotes": ["<exact excerpt from draft_text>"]
    },
    "gate_5_trust_and_close": {
      "score": 18,
      "status": "pass",
      "rationale": "Explicit IAM/privacy governance and crisp, article-fit closing ramp.",
      "evidence_quotes": ["<exact excerpt from draft_text>"]
    }
  },
  "blocking_findings": [
    {
      "gate": "gate_4_proof_and_ecosystem",
      "severity": "error",
      "excerpt": "<optional draft excerpt>",
      "issue": "<concrete editorial or technical flaw>",
      "fix": "<specific, actionable rewrite instruction>"
    }
  ],
  "summary": "Concise 1-2 sentence overall assessment."
}
```
