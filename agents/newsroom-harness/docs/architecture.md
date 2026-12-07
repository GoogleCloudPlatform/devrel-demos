# Glowworm Newsroom: plugin architecture and native subharness

**Glowworm Newsroom** is a collaborative writing workshop for AI agents packaged as a native Antigravity plugin.
It pairs a zero-dependency Python verification engine with a **subharness**, a deterministic enforcement loop that runs directly inside Antigravity's own agent lifecycle using lifecycle hooks, bundled subagents, and an interactive Newsroom app.

Instead of relying on prompt compliance alone, the subharness keeps article constraints pinned in context, blocks policy violations before edits hit disk, automatically lints every saved draft, and requires drafts to pass both deterministic and writer-blind editorial quality gates before finishing, all with zero external API keys and zero third-party Python dependencies.

---

## Why a subharness inside Antigravity

When building an agentic workflow with strict quality gates, teams usually face a trade-off between two extremes:

- **Prompt-only skills:** Lightweight to ship, but enforcement is advisory.
  Long sessions lose `"do not"` rules after context compaction, agents skip linters when rushing, and review subagents inherit the writer's own framing unless carefully isolated.
- **External standalone harnesses:** Provide deterministic loop control, but force users to manage separate API keys, isolated virtual environments, proxy allowlists, and duplicate tool adapters outside their primary agent workspace.

The **subharness ("harness in a harness")** pattern resolves this trade-off by letting Antigravity handle model execution, authentication, and workspace tools while injecting deterministic guardrails and quality gates through Antigravity's native plugin primitives:

| Dimension | Prompt-only skill | Standalone SDK harness | Glowworm native subharness |
| :--- | :--- | :--- | :--- |
| **Model pool & auth** | Antigravity native | External API keys required | Antigravity native (zero keys) |
| **Constraint persistence** | Decays across compaction | Re-injected by custom loop | Re-injected by `PreInvocation` hook |
| **Safety & policy gates** | Advisory prose rules | Custom tool wrapper | Hard-blocked by `PreToolUse` hook |
| **Draft verification** | Agent must remember to lint | Post-step hook in SDK | Automatic via `PostToolUse` hook |
| **Publish quality gate** | Agent decides when to stop | Custom outer retry loop | Enforced by `Stop` hook |
| **Critic isolation** | Manual subagent prompts | Separate API client call | Bundled read-only subagents & cross-family swarm |
| **Runtime dependencies** | None | SDK + async/HTTP packages | Python 3.12+ stdlib only |

---

## System architecture

Antigravity hosts the conversation loop and tool runtime.
When the Glowworm plugin is enabled, Antigravity automatically mounts five layers from the repository root: the editorial workflow skill, the interactive Newsroom app, the four lifecycle hooks, the two writer-blind critic subagents, and the shared verification engine.

```mermaid
flowchart TD
    Host["Antigravity Host Agent Loop"]

    subgraph Plugin["Glowworm Plugin Bundle (Zero External Deps)"]
        Skill["Editorial Skill<br/>Workflow & Voice Blueprints"]
        MCP["Newsroom MCP App<br/>Interactive 16-bit Workshop UI"]
        Hooks["Lifecycle Hooks<br/>PreInvocation | PreToolUse | PostToolUse | Stop"]
        Agents["Bundled Blind Critics<br/>Technical Chair & Writing Chair"]
        Engine["Verification Engine (Python stdlib)<br/>Linter, Cuts Ledger, Critic Scoring, Telemetry"]
        Memory["Local Memory<br/>Per-Chat Bindings, Cuts Ledgers, Critic History"]
    end

    Host -->|"Loads workflow"| Skill
    Host -->|"Renders inline UI"| MCP
    Host -->|"Fires lifecycle hooks"| Hooks
    Host -->|"Delegates blind review"| Agents
    Hooks --> Engine
    MCP --> Engine
    Engine --> Memory
```

---

## Part 1: The Glowworm plugin bundle

The plugin ships as a single self-contained directory ([plugin.json](../plugin.json)) with `59` tracked files, `25` stdlib Python modules, zero symlinks, and zero external packages.

### Bundle anatomy

| Path | Role in Antigravity |
| :--- | :--- |
| [plugin.json](../plugin.json) | Plugin manifest defining the display name, logo, and starter prompts. |
| [hooks.json](../hooks.json) | Registers the four lifecycle hooks that enforce the subharness. |
| [mcp_config.json](../mcp_config.json) | Launches the interactive Newsroom UI server ([bin/glowworm-mcp](../bin/glowworm-mcp)). |
| [skills/glowworm/SKILL.md](../skills/glowworm/SKILL.md) | Canonical editorial runbook (mirrored at [SKILL.md](../SKILL.md)). |
| [agents/glowworm-technical-chair.md](../agents/glowworm-technical-chair.md) | Writer-blind Chair 1 subagent for technical accuracy and sourcing (Gates 4 and 5). |
| [agents/glowworm-writing-chair.md](../agents/glowworm-writing-chair.md) | Writer-blind Chair 2 subagent for structure, voice, and prose craft (Gates 1, 2, and 3). |
| [references/](../references/executive-arc.md) | Voice blueprints ([executive-arc.md](../references/executive-arc.md), [technical-arc.md](../references/technical-arc.md)), editorial rubric ([critic-rubric.md](../references/critic-rubric.md)), and sourcing guide ([reputable-sources.md](../references/reputable-sources.md)). |
| [rules/office_rules.json](../rules/office_rules.json) | Registry for promoted cross-article editorial rules learned over time. |
| [bin/glowworm](../bin/glowworm) & [glowworm/](../glowworm/cli.py) | Pure-Python CLI and verification engine powering linting, cuts, intake, critics, telemetry, and hooks. |

### Core engine layers

1.  **Virtual Newsroom Workshop:**
    Renders an inline 16-bit pixel-art Newsroom interface showing your current station (from **Wire Desk** through **The Press**), live Trust and Writing grades, pacing, an intake form, and a one-click broom button that compacts older projects while keeping active work untouched.
2.  **Lifted Evidence Cuts & Google Docs Intake:**
    Maintains a per-article memory ledger that pins facts, quantified metrics, verbatim quotes, prohibitions, and protected voice anchors to exact source spans, ranked by authority tier so reviewer comments cannot quietly overwrite publisher policies or author directives.
    Supports multi-tab detection on intake (`--tabs-json`), condensed blocker summaries (`cuts brief --compact`), and spacing-aware Google Docs batch exports.
3.  **Stage 1 Deterministic Linter & Trust Score:**
    Evaluates drafts against Executive, Technical, or Blend voice profiles across structural, privacy, cadence, anti-AI-slop, and source-grounding checks, including morphological stem matching for qualifiers and smart handling of repeated qualified entity tokens.
    Requires a **Trust Score of 87+ (B+)** with zero blocking errors to advance.
4.  **Stage 2 Two-Chair Staggered Blind Critic Engine:**
    Packages chair-scoped, slimmed Critic Packets (< 46 KB so reviewers read them in a single call) without writer reasoning, runs **Chair 1 (Technical)** before **Chair 2 (Writing)** to catch factual gaps first, validates structured verdicts against the exact draft revision, and computes a deterministic **Writing Score (87+ / B+ required)** across five 20-point gates.

---

## Part 2: The native Antigravity subharness

The subharness wires the verification engine directly into Antigravity's agent loop through [hooks.json](../hooks.json), [glowworm/hooks_cli.py](../glowworm/hooks_cli.py), and the two bundled critic subagents.

### Conversation-scoped activation

> [!IMPORTANT]
> The subharness is **scoped per conversation**, not globally across all chats.
> When you open the Newsroom in Chat A (via the Newsroom app or CLI), only Chat A binds to the subharness, recording its own article and voice in local memory without ever inheriting an older article from another chat.
> Any other chat you open stays completely untouched, even while Chat A is active, and you can run two different articles in parallel across separate chats.
> Leaving the Newsroom unbinds that conversation immediately, and toggling the plugin off in Customizations disables all hooks entirely.

### The four lifecycle hooks

| Hook | Purpose | High-level behavior |
| :--- | :--- | :--- |
| **`PreInvocation`** | Pin constraints and live progress | Once an article ledger is assigned to the chat, injects a compact summary of the active article, voice, **live station** (`01 // WIRE DESK` through `05 // THE PRESS`), forbidden terms, protected voice anchors, and publish bar. Switches to a publish-ready notice once both B+ bars clear, and deduplicates automatically to keep context clean. |
| **`PreToolUse`** | Hard-block unsafe actions | Intercepts command execution and file edits before they run. Blocks Google Docs writes aimed at an original source tab instead of a `(glowworm)` working tab (resolving inline shell variables automatically), and blocks draft edits containing active NDA/prohibition terms, internal corporate links, or API keys. Repository documentation files are automatically exempt. |
| **`PostToolUse`** | Track sessions & auto-lint drafts | Auto-binds the conversation when the Newsroom opens or creates a new article ledger, tracks when a Stage 2 blind review is in flight, and runs the deterministic linter immediately after a draft file is saved, returning the Trust Score, pacing, and top issues right alongside the save result. |
| **`Stop`** | Enforce the B+ publish bar | Before the agent finishes a drafting turn, verifies that the edited draft cleared both Stage 1 (Trust Score >= 87) and Stage 2 (Blind Critic >= 87 for that exact revision). Yields cleanly when background tasks or an in-flight swarm/subagent review is running, prevents infinite retries, and leaves non-drafting Q&A turns unblocked. |

### Bundled writer-blind subagents

To prevent the writer's reasoning from biasing review, the Two-Chair Blind Critic Desk ships both as cross-family swarm workflows (when pinning distinct model families) and as bundled read-only Antigravity subagents:

| Subagent | Scope | Weight | Access boundary |
| :--- | :--- | :--- | :--- |
| **Technical Chair** ([glowworm-technical-chair.md](../agents/glowworm-technical-chair.md)) | Proof, technical accuracy, ecosystem fit, governance defaults, and practical close (Gates 4 & 5) | `40 pts` | Read-only plus web search for primary source verification. Cannot edit files, run commands, or grade prose style. |
| **Writing Chair** ([glowworm-writing-chair.md](../agents/glowworm-writing-chair.md)) | Opening hook, scannability, non-repetition, voice integrity, human rhythm, and Author DNA (Gates 1–3) | `60 pts` | Strictly read-only on the Critic Packet. Cannot invent metrics, modify drafts, or grade technical claims. |

Both chairs apply anti-churn calibration (separating substantive flaws from minor stylistic preferences, with clear `19–20/20` anchors for zero-error drafts) and must ground passing gates with verbatim quotes from the draft.

---

## End-to-end drafting turn lifecycle

```mermaid
sequenceDiagram
    participant U as User
    participant A as Antigravity Host
    participant H as Glowworm Subharness
    participant C as Blind Critic Chairs

    U->>A: "Load Glowworm Newsroom" & submit draft
    A->>H: PostToolUse (Newsroom open / intake)
    H-->>A: Binds conversation & article ledger

    A->>H: PreInvocation
    H-->>A: Pins active cuts, live station, prohibitions, and voice anchors

    A->>H: PreToolUse (save draft.md)
    alt Contains forbidden term or sensitive link
        H-->>A: Blocked with exact policy reason
        A->>A: Removes violation and retries
    else Clean draft
        H-->>A: Allowed
    end

    A->>H: PostToolUse (save draft.md)
    H-->>A: Returns instant Auto-Lint summary (Trust Score 100/A+)

    A->>C: Delegates Chair 1 (Technical), then Chair 2 (Writing)
    Note over A,H: Stop hook yields cleanly while blind critics run
    C-->>A: Returns independent gate scores & findings
    A->>A: Records combined Writing Score (92/A-)

    A->>H: Stop check
    H-->>A: Verified (Stage 1 >= 87 & Stage 2 >= 87) -> Approved to finish
    A-->>U: Delivers verified draft & Newsroom summary
```

---

## Verification and dogfooding lessons

- **Automated test suite:** All `149` unit tests (covering lifecycle hooks, conversation isolation, swarm yielding, slim packets, and subagent validation) run in ~`2.5` seconds using only the Python standard library.
- **Real-world dogfooding speedup:** Fixing the initial `Stop`/swarm deadlock, slimming Critic Packets from ~75 KB down to ~22–35 KB for single-call reads, and eliminating stale-article bleed cut an end-to-end multi-chair Google Docs rewrite from `369` steps down to `155` steps with zero deadlocks while clearing **A+ Trust** and **A- Writing**.
- **Explicit allow decisions in pre-tool hooks:** Live testing inside Antigravity showed that returning an empty response from a pre-tool hook is treated as a block.
  Every non-blocking path returns an explicit allow decision so the subharness never locks out safe workspace actions.
- **Zero workspace clutter & symlink-safe state:** Per-conversation bindings and ephemeral hook state live inside gitignored `memory/` with symlink checks and atomic writes, keeping `git status` clean without relying on shared `/tmp` state files.
- **Live plugin distribution:** Linking the repository into Antigravity's plugins folder activates hooks, skills, the Newsroom app, and bundled critic subagents live with a single toggle, backed up to Google Drive.
