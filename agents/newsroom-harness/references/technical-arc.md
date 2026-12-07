# Empirical Technical Writing Guide (Category B & Applied Cloud Engineering Corpus)

This reference is the engineering-voice companion to [executive-arc.md](./executive-arc.md). It documents the structural, cadence, and anti-AI-tell benchmarks used to calibrate Glowworm's `--voice technical` profile (`CLOUD_TECHNICAL_PROFILE`) against public Google engineering, research, and developer articles—covering systems deep dives, applied cloud architecture explainers, and production playbooks—paired with deterministic anti-AI craft diagnostics.

> **Copyright & Attribution Note:** This reference links only to public Google, Google Research, Google DeepMind, and Google Developers articles for structural and statistical reference. Individual author names and third-party prose are omitted.

---

## Google Engineering Benchmark Corpus (10 Public Articles)

| Benchmark Article | Publication | Archetype | Primary Structural Strength |
| :--- | :--- | :--- | :--- |
| [Towards a Science of Scaling Agent Systems: When and Why Agent Systems Work](https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/) | Google Research | Empirical Systems Study | Quantitative scaling principles across 180 agent configurations with clear failure boundaries |
| [Chain-of-Agents: Large Language Models Collaborating on Long-Context Tasks](https://research.google/blog/chain-of-agents-large-language-models-collaborating-on-long-context-tasks/) | Google Research | Architecture Deep Dive | Concrete worker-manager pipeline framing and honest comparisons against RAG and truncation |
| [AlphaEvolve: A Gemini-powered coding agent for designing advanced algorithms](https://deepmind.google/discover/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/) | Google DeepMind | Systems & Algorithm Engineering | Clear 4-stage evaluator loop tied to real infrastructure gains (Borg, TPUs, JAX kernels) |
| [Competitive programming with AlphaCode](https://deepmind.google/discover/blog/competitive-programming-with-alphacode/) | Google DeepMind | Empirical Deep Dive | Grounded benchmark methodology, sampling trade-offs, and candid limitations |
| [RoboCat: A self-improving robotic agent](https://deepmind.google/discover/blog/robocat-a-self-improving-robotic-agent/) | Google DeepMind | Embodied AI Architecture | Concrete physical-task loop showing data flywheel mechanics without hype |
| [The open AI-native stack on Kubernetes: From open models to distributed inference and agents](https://cloud.google.com/blog/topics/developers-practitioners/the-open-ai-native-stack-on-kubernetes-from-open-models-to-distributed-inference-and-agents/) | Developers & Practitioners Blog | Platform Architecture | Distributed systems framing (`llm-d`, KubeRay, Kueue) solving concrete KV-cache & GPU bottlenecks |
| [Build Cross-Language Multi-Agent Team with Google's Agent Development Kit and A2A](https://developers.googleblog.com/en/build-cross-language-multi-agent-team-with-googles-agent-development-kit-and-a2a/) | Google Developers Blog | Production Playbook | Practical cross-language protocol design (`ADK` + `A2A`) with runnable architecture |
| [How A2A is Building a World of Collaborative Agents](https://developers.googleblog.com/en/how-a2a-is-building-a-world-of-collaborative-agents/) | Google Developers Blog | Protocol Architecture | Open interoperability framing without vendor lock-in |
| [Multi-model agent routing deep technical explainer](https://x.com/GoogleCloudTech/status/2099507349828350285) | `@GoogleCloudTech` | **Deep Technical Explainer** | Measured empirical sample (`1,801w`, `20.3%` bullets, `29.0w` avg para, `0.510` CV, `FK 9.0`) |
| [7 ways to lock down AI agent sandboxes in production (beyond Docker containers)](https://dev.to/googleai/7-ways-to-lock-down-ai-agent-sandboxes-in-production-beyond-docker-containers-2bg3) | `@googleai` | **Production How-To Playbook** | Measured empirical sample (`1,142w`, `23.5%` bullets, `67.2w` avg para, `0.698` CV, `FK 11.6`) |

---

## Calibrated Human Engineering Targets (`technical` Profile)

| Metric | Applied Engineering Range | Glowworm `technical` Target |
| :--- | :---: | :---: |
| **Word Count (`soft_max_words`)** | `1,100–3,500w` | Warn `> 3,500w` |
| **Bullet Block Ratio** | `0%–45%` | `0%–45%` (prose-first; warns `> 45%`) |
| **Bold-Colon Lead-Ins (`**Intro:**`)** | Rare (`<= 3`) | **`<= 3` total per article** (vary with `**Intro.** Deep dive...`, `Intro. Deep dive...`, or prose) |
| **Paragraph Length** | avg `29–68w`, max `60–145w` | avg `<= 72w`, max `<= 145w` |
| **Sentence Length** | avg `15–24w` | avg `<= 24.0w`, single-sent warn `> 44w` (`> 34w` exec) |
| **Sentence Burstiness (`CV = stdev / mean`)** | **`0.44–0.70`** | **`>= 0.34`** (warn `MONOTONOUS_RHYTHM`) |
| **Flesch-Kincaid Grade** | `8.0–14.5` | `7.0–16.5` (ideal `<= 14.5`) |
| **Quantified Proof (`numbers_per_1k`)** | `1.5–28 / 1k` | `>= 1.5 / 1k` |
| **Pronoun Grounding (`we/our/you/your`)** | `6–52 / 1k` | `>= 6.0 / 1k` (`I/my` allowed) |
| **Governance Pillar Terms** | `0–5` | `>= 0` (contextual, not forced) |
| **Markdown Tables & Code Blocks** | Common | Allowed (`allow_markdown_tables=True`) |
| **Exclamation Marks** | Occasional | Allowed (`allow_exclamation_marks=True`) |
| **Commitment Closing Boilerplate** | Rare | Not required (`require_commitment_closing=False`) |
| **Architectural Idioms** | `"dumb pipes"`, `"dumb terminal"` | Exempt from slang linter |

---

## Two Applied Technical Archetypes

High-signal engineering posts earn trust through **causal explanation in prose** rather than slide-deck bullet stacks. Pick the blueprint that matches the reader's job-to-be-done:

### Archetype A: Deep Technical Explainer (e.g., `@GoogleCloudTech` X Article Style)
Best for multi-system architecture walk-throughs, model-routing trade-offs, and benchmark-backed technical decisions (`~1,400–2,600w`, crisp `25–45w` paragraphs, `CV >= 0.45`):

1. **Skin-in-the-Game Pain Opener:** Lead with a real operational failure, surprise bill, or latency cliff—never macro industry throat-clearing.
2. **Sharp 1-Sentence Thesis Pivots:** Anchor transitions with blunt, memorable standalone claims (*"We can do better."*, *"That is a mistake."*).
3. **Honest Setup Friction & Runnable Receipts:** Name configuration gotchas openly (exact flags, casing traps, required project-level opt-ins) and pair copy-pasteable CLI/`curl` commands with real `403`/`409` error payloads so readers know what normal vs. broken output looks like.
4. **Empirical Cleanroom Comparison:** Back claims with side-by-side measurements (exact tokens, latency seconds, unit dollars) and architecture/equation visuals rather than "Twitter vibes" or abstract leaderboards.
5. **Anti-Hype Reality Check:** Critique over-engineered alternatives honestly and state a grounded engineering verdict (*"Keep it boring"*).
6. **Decision Mental Model:** Close by teaching a reusable framework (such as net Task ROI vs. raw $/1M pricing) rather than generic commitment boilerplate.

### Archetype B: Production How-To Playbook (e.g., `@googleai` Dev.to Tutorial Style)
Best for numbered security hardening guides, production checklists, and migration playbooks (`~900–1,600w`, self-contained `50–120w` numbered items, `CV >= 0.50`):

1. **Superpower → Reality-Check Hook:** Open with the easy laptop experience, pivot sharply (*"Then reality sets in."*), and list the concrete production failure modes that break naive defaults.
2. **Actionable *"Do X, Not Naive Y"* Numbered Headings:** State both the production defense and the trap it replaces right in the bold numbered lead-in.
3. **Concrete Exploit or Cost Math per Item:** Prove *why* each control matters using concrete numbers (millisecond exfiltration windows, loop-based cap bypasses, idle CPU multipliers) instead of vague warnings.
4. **Organic Product Weaving:** Introduce concrete platform services (serverless runtimes, sandboxed clusters, secret managers, network perimeters, tracing) strictly as real implementations of each engineering principle—never as detached marketing copy.
5. **Tight Recap + Practitioner CTA:** Summarize the core architectural checklist in one tight closing paragraph and optionally invite technical discussion.

---

## Editorial Boundaries & Documented Contradictions

Real published samples contain deliberate channel tensions. Glowworm resolves them explicitly rather than blurring standards:

1. **Channel Hygiene (`cloud.google.com/blog` & Dev.to vs. X Social Articles):**
   - *Contradiction:* X-native tech articles occasionally include celebratory emojis (`🎉`) or social follow CTAs, whereas official `cloud.google.com/blog` and Dev.to engineering playbooks remain emoji-free.
   - *Glowworm boundary:* Keep `allow_emojis=False` on `CLOUD_TECHNICAL_PROFILE` by default. Authors intentionally publishing an X-native thread can add a per-article ledger override (`glowworm cuts add --kind delta --payload '{"field":"allow_emojis","value":true}'`).
2. **Human Authenticity vs. Copy-Editing Hygiene:**
   - *Contradiction:* Raw social drafts sometimes contain typos, `!!!` punctuation, or unfenced commands that feel unvarnished, while overly sanitized AI drafts feel "too clean" and bloodless.
   - *Glowworm boundary:* Cultivate **intellectual & structural authenticity** (real operational pain, honest setup gotchas, opinionated trade-offs, bursty cadence `CV >= 0.44`) without importing typos, multi-exclamation (`!!!`), or sloppy formatting.
3. **Paragraph Density (Explainer `~29w` vs. Playbook `~67w`):**
   - *Contradiction:* Deep explainers favor short, punchy paragraphs (`~29w` avg) while numbered how-to playbooks bundle a full threat + mitigation into denser `~67w` blocks.
   - *Glowworm boundary:* `CLOUD_TECHNICAL_PROFILE` (`min_avg_para_words=20.0`, `max_avg_para_words=72.0`, `max_para_words=145`, `max_sentence_words=44`) intentionally accommodates both without forcing one cadence onto the other.
4. **Occasional AI-Assist Sheen in Published Tech Posts:**
   - *Contradiction:* Even strong editor-approved technical posts occasionally slip in a filler phrase (`"let's be honest"`) or a cluster of rule-of-three lists.
   - *Glowworm boundary:* Keep anti-AI-tell checks (`MODERN_AI_TIC`, `TRIPLET_OVERUSE`, `AIR_QUOTE_OVERUSE`, `MONOTONOUS_RHYTHM`, `BULLET_OVERUSE`) as `-3` **warnings**, never hard errors—so strong human drafts still clear `B+ / 87` while unedited AI slop stacks warnings and fails.

---

## Anti-AI-Tell Craft Rules (Deterministic & Qualitative)

Glowworm enforces high-signal anti-AI writing craft rules across **both** `executive` and `technical` voices as `warning`-level diagnostics (isolated natural uses pass; stacked AI tics pull the draft below the `B+ / 87` floor):

1. **Break Metronomic Cadence (`MONOTONOUS_RHYTHM` — `sentence_length_cv`):**
   - **Empirical signal:** Measured human engineering posts exhibit strong sentence-length burstiness (`CV = 0.44–0.70`), whereas unedited LLM prose clusters around `0.25–0.31`.
   - **Fix:** Mix short, blunt 3–8 word assertions (*"Cold starts hurt."*, *"The numbers were blunt."*) with fuller 22–30 word causal sentences.
2. **Write Prose, Not an Escaped Slide Deck (`BULLET_OVERUSE` & `BOLD_COLON_LEAD_OVERUSE`):**
   - **Thresholds:** `> 45%` bullet blocks (`BULLET_OVERUSE`) in both `technical` and `executive`, and `> 3` repetitive `**intro:** explanation` blocks (`BOLD_COLON_LEAD_OVERUSE`).
   - **Fix:** Some bullets are great, too many are not — keep prose as the majority of the post, convert secondary lists into flowing paragraphs, and vary item lead-ins using `**Intro.** Deep dive...` or `Intro. Deep dive...` instead of repeating `**Intro:**`.
3. **Drop Formulaic Rule-of-Three Saturation (`TRIPLET_OVERUSE`):**
   - **Threshold:** `>= 4` triads (`X, Y, and Z`) at `> 4.5 / 1k` words, OR `>= 3` consecutive prose paragraphs containing triads.
   - **Fix:** Vary list cardinality—give two specific mechanisms or one concrete example instead of padding every clause into a neat triplet.
4. **Eliminate Unattributed Scare Quotes (`AIR_QUOTE_OVERUSE`):**
   - **Threshold:** `>= 4` short lowercase unattributed air quotes at `> 5.0 / 1k` words (exempting single characters like `"n"`, numbers like `"2"`, Title Case spec titles like `"Unicode Text Segmentation"`, inline code literals, attributed quotes, and pinned ledger quotes).
   - **Fix:** Commit to the precise engineering term or define it plainly without winking quotation marks (`"smart"`, `"simple"`, `"just works"`).
5. **Cut Contrastive Reversals, Transition Crutches & Em-Dash Pileups (`MODERN_AI_TIC`):**
   - **Contrastive reversals:** Remove `"It isn't X; it's Y"`, `"This isn't X. It's Y"`, `"not just X — it's Y"`, and `"beneath the surface"`.
   - **Stacked transition crutches (`>= 2`):** One natural `"Moreover,"` or `"Furthermore,"` is allowed; stacking formal sentence-initial crutches (`Moreover,`, `Furthermore,`, `Consequently,`, `Additionally,`, `In addition,`, `Ultimately,`) is flagged.
   - **Em-dash discipline:** Keep em-dashes `<= 4.0 / 1k` words (when `>= 4` appear) and avoid stuffing `>= 2` em-dashes into a single sentence.
6. **Guard Against Sterile "Too Clean" Polish (Blind Critic Gate 3):**
   - Even when deterministic checks pass, the Blind Critic penalizes hollow universal truisms disguised as insight, overly symmetrical prose, and sanitized summaries that erase real engineering friction or author perspective.
