# Glowworm Reputable Sources & Public Data Troves Guide

Newsroom agents are **actively encouraged** to run `search_web` to verify product behavior, fill evidence gaps, and expand thin drafts with concrete, attributable proof from high-trust primary sources.

Always prefer **primary sources** (official documentation, peer-reviewed papers, public statistical agencies, standards bodies, and direct vendor announcements) over secondary summaries.

---

## Tier 1: Official Product, Cloud & Platform Documentation

Use these first for feature behavior, default vs. opt-in settings, pricing, quotas, terms, and partner announcements:

- **Major Cloud Platform Docs, Pricing & Terms:** `cloud.google.com/docs`, `cloud.google.com/architecture`, `cloud.google.com/blog`, `cloud.google.com/pricing`, `cloud.google.com/spot-vms`, `cloud.google.com/terms/service-terms`, `cloud.google.com/security/compliance`, `docs.aws.amazon.com`, `learn.microsoft.com/azure`
- **AI Lab & Research Docs:** `deepmind.google`, `research.google`, `ai.google.dev`, `docs.anthropic.com`, `platform.openai.com/docs`
- **Upstream Open-Source & Partner Docs:** Official project documentation and release notes (e.g., `kubernetes.io/docs`, `pytorch.org/docs`, `mujoco.readthedocs.io`, `huggingface.co/docs`, official organization repositories on `github.com`)

---

## Tier 2: Peer-Reviewed Research, Preprints & Independent Benchmarks

Use these for empirical results, model evaluations, systems performance, and scientific claims:

- **Scholarly Literature & Preprints:** `arxiv.org`, `scholar.google.com`, `semanticscholar.org`, `openalex.org`, `pubmed.ncbi.nlm.nih.gov`, `nature.com`, `science.org`, `acm.org`, `ieee.org`
- **AI, ML & Systems Benchmarks / Leaderboards:**
  - **MLCommons / MLPerf:** `mlcommons.org`
  - **Stanford HAI AI Index & HELM:** `hai.stanford.edu`, `crfm.stanford.edu/helm/`
  - **SWE-bench & Coding Evals:** `swebench.com`
  - **LMSYS / Chatbot Arena:** `lmsys.org`, `lmarena.ai`
  - **Open Model Cards & Papers:** `huggingface.co`, `huggingface.co/papers`

---

## Tier 3: Public Data Troves, Standards Bodies & Industry Surveys

Use these for macroeconomic context, labor/industry trends, security frameworks, and empirical developer data:

- **Economic, Labor & Global Data Troves:**
  - **U.S. Bureau of Labor Statistics (BLS):** `bls.gov`
  - **Federal Reserve Economic Data (FRED):** `fred.stlouisfed.org`
  - **U.S. Census Bureau:** `census.gov`
  - **World Bank Open Data:** `data.worldbank.org`
  - **OECD Data:** `data.oecd.org`
  - **Our World in Data:** `ourworldindata.org`
  - **IMF Data:** `imf.org/en/Data`
- **Security, Compliance & Technical Standards:**
  - **NIST & NVD:** `nist.gov`, `csrc.nist.gov`, `nvd.nist.gov`
  - **CISA:** `cisa.gov`
  - **MITRE ATT&CK:** `attack.mitre.org`
  - **OWASP:** `owasp.org`
  - **IETF RFCs & ISO/IEC:** `rfc-editor.org`, `iso.org`
- **Cloud-Native, DevOps & Developer Surveys:**
  - **DORA (State of DevOps / AI-Assisted Software Delivery):** `dora.dev`
  - **Cloud Native Computing Foundation (CNCF):** `cncf.io`
  - **Stack Overflow Developer Survey:** `survey.stackoverflow.co`
  - **GitHub Octoverse:** `github.blog/news-insights/octoverse`
- **Corporate & Regulatory Primary Filings:**
  - **SEC EDGAR** (`sec.gov/edgar`) and official company newsrooms / press releases for public partner disclosures

---

## Tier 4: Reputable Technical & Business Reporting (Lead-Finder Only)

Established engineering blogs and newsrooms (`reuters.com`, `bloomberg.com`, `ft.com`, `economist.com`, `arstechnica.com`, `spectrum.ieee.org`, `cloudflare.com/blog`, `stripe.com/blog`, `netflixtechblog.com`) are strong starting points for discovering facts—**follow their citations and link the underlying primary paper, filing, or official announcement whenever available.**

---

## Low-Trust Sources to Avoid as Primary Proof

Do **not** ground claims or statistics solely on:
- Anonymous forum threads or unverified social posts
- SEO content farms, AI-generated listicles, or "top 100 statistics" aggregator posts lacking a verifiable primary survey
- Outdated third-party pricing or product tutorials when official documentation exists

---

## Research, Ledger & Expansion Hygiene Rules

1. **One real upstream URL per ingested source (`--role research_notes`):**
   - When summarizing findings from `search_web`, ingest each verified source under its **actual upstream `https://...` URI** using `--role research_notes` (not a single catch-all local file!) — either inline inside a single `glowworm cuts add-batch` JSON array (`"source_uri": "https://...", "source_text": "..."`, which auto-ingests atomically under `research_notes`) or via `glowworm cuts ingest-source`. This grounds every metric for `UNGROUNDED_METRIC` without triggering `UNATTRIBUTED_SOURCE_COPY` self-plagiarism errors against your own notes, while keeping source URL provenance exact for the Blind Critic and inline hyperlinks.
   - Use `--role reference` when ingesting **verbatim pasted external text** (papers, specs, press releases) so Glowworm continues enforcing the `>= 10`-word anti-copy rule.
2. **Hyperlink every external claim inline:**
   - Every partner announcement, benchmark, pricing figure, or external statistic added via web research must carry a clickable inline Markdown link to its primary URL in the draft body.
3. **Verify stack and runtime applicability:**
   - Confirm that any benchmark or throughput number applies to the exact runtime, framework, and hardware described in the article (for example, never cite a JAX/MuJoCo MJX throughput figure as proof for a PyTorch/Gymnasium pipeline unless explicitly contrasting the two stacks).
4. **Verify default vs. opt-in behavior against official docs:**
   - Check official documentation before claiming a security, logging, or governance feature is automatic vs. opt-in (for example, BigQuery records Data Access audit logs by default, whereas Cloud Storage Data Access audit logs require explicit opt-in).
5. **Know the boundary — Public Research vs. Author-Only Facts:**
   - **Research and expand autonomously:** official product docs, pricing/Spot mechanics, governance defaults, public benchmarks, macro data troves, and published partner announcements.
   - **Ask the author (never fabricate):** unpublished internal run metrics, private customer names/quotes under NDA, or unannounced product dates.
