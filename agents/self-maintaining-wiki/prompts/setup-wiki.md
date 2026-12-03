# Personal, Self-Maintaining Wiki

Help me create a personal wiki, organized in a single Google Doc, that helps me triage and keep track of my most important information. It should be the one-stop-shop where I can see my priorities, key documents, links, and meeting takeaways. This prompt describes exactly how it should be structured. But first:

**Before you build anything**, check what’s already enabled. For sources that are not enabled, give me an interactive checklist to specify which I’d like to enable, and a reason why you need access to that thing. i.e.

- [x] **Google Drive + Docs** — required. Creates and edits the wiki itself, and finds my recent documents to seed the Links tab.
- [ ] **Google Meet notes** — pulls my meeting notes and action items into the Meeting Notes tab. (If Meet isn't available, Gmail works instead: notes arrive as "Notes by Gemini" emails.)
- [ ] **Google Calendar** — find deadlines and be aware of upcoming meetings.
- [ ] **Google Tasks** — create and complete tasks from my action items.
- [ ] **Gmail** — deduce my priorities and notice important TODOs in email.

Then go get approvals for the selected things.

Create the wiki: a single Google Doc called "<My Name>'s Wiki" with these tabs (use the emojis in the tab names):

- 🧭 Start Here
- 🎯 Priorities
- 🔗 Links
- 📓 Meeting Notes
- ✅ Tasks (top-level if Google Tasks is not enabled; under 🤖 Internal if it is)
- 🤖 Internal
    - 🌙 Dreaming Synthesis
    - 📦 Misc

### 🧭 Start Here

My daily hub. Three sections:

- **⭐ Quick Grab** — the handful of links I need right now to do my current P0 work.
- **🗺️ Tabs in This Wiki** — one line per tab, linking to it.
- **🔌 Connections** — a plain list of what this wiki pulls from (Meet notes, Tasks, Drive, etc.), based on what I enabled.

Build this tab **last**, once the others exist.

### 🎯 Priorities

My P0 / P1 / P2 list. Ask me whether I want to tell you my priorities myself, or whether you should deduce them from my recent email, calendar, and documents. Format:

- **🔥 P0: Active Sprint**
    - **<Deliverable>**
        - <one line of what I'm actually doing>
        - **Key Links:** Link • Link • Link
- **🟠 P1: Next Up**
    - **<Deliverable>**
        - **Key Links:** …
- **🔵 P2: Backlog**
    - **<Deferred item>** — a few lines of context is fine here

Keep it lean: no status updates or filler content. Just deliverables and links. Always prefer conciseness.

### 🔗 Links

An index of every external doc, deck, sheet, and link I care about.

1. Seed it from whatever I enabled: Drive files I've recently opened or edited, docs linked from recent Meet notes, links in starred email.
2. Start with a ## 🧭 Directory of in-doc jump links to each section. Build it correctly, in this order: 
    1. Group the links into logical sections first
    2. Write each section title as a real Heading 2 (not bold text) and fill in its links
    3. Only after all sections exist, re-read the doc to get each heading's ID
    4. Write the Directory as one line per section using a native heading link (updateTextStyle with link.headingId) — never a Markdown #anchor or a pasted #heading= URL, since those don't jump. Re-read the doc and verify each Directory entry's link.headingId matches a real heading before reporting done. If you later add, rename, or rewrite a section, rebuild its Directory link the same way (heading IDs change when a heading is recreated).
3. Every entry is **one line**: `**[Title](URL)** — short description`. No tables.
4. Dedupe by URL.

### 📓 Meeting Notes

Notes from my meetings, **newest at the top**. One entry per meeting:

- **YYYY-MM-DD — <Meeting title>**
    - As many takeaway bullets as are actually important to me — if none, none; if five, five. Use my priorities in order to help decide what’s worth listing here.
    - **Action items:** ☐ <item>
    - **Links shared:** <also added to the Links tab>

Ask me which meetings to log (all of them, only ones I attended, only ones I organized, …). Then backfill from the last two weeks of Meet notes you can access.

### ✅ Tasks

My open action items from meetings and email: ☐ <item> — (<source>, YYYY-MM-DD). Put this tab at the top level if Google Tasks is not enabled, or nest it under 🤖 Internal if Google Tasks is enabled (and sync both ways with my default Google Tasks list).

### 🤖 Internal

This tab is for you, not me — I shouldn't need to open it.

- **🌙 Dreaming Synthesis** — a log of every overnight consolidation pass, newest first. Create it with just a one-line description for now.
- **📦 Misc** — things I might want to come back to someday but that aren't important enough to bring to my attention now (e.g., "get laser certified one day").

### Order of operations

1. Show the connections checklist, request access for what I pick, and ask for the wiki name.
2. Create the doc and all tabs.
3. Priorities (ask first).
4. Links (seed).
5. Meeting Notes (ask which meetings, then backfill).
6. Internal (empty scaffolding) and ✅ Tasks (backfill from the action items in Meeting Notes and, if Gmail is enabled, open TODOs in email; if Google Tasks is enabled, do the first two-way sync).
7. Start Here.
8. Send me the link and a 3-line summary of what you filled in and what you skipped.
9. Set up the nightly pass. If the `wiki-dream` skill isn't installed yet, fetch [`skills/wiki-dream/SKILL.md`](https://raw.githubusercontent.com/GoogleCloudPlatform/devrel-demos/main/agents/self-maintaining-wiki/skills/wiki-dream/SKILL.md) and create/package it as the `wiki-dream` skill for me to save (don't ask me to download and upload it manually unless your environment can't create skills in chat, and don't try to invent it from memory). Once it's saved, ask me when the nightly pass should run (suggest a default of 2 AM) and schedule it. Also ask if I want an optional daytime comment watcher (see **Optional: Near-Real-Time Comment Watcher (Polling)** below).

## Optional: Near-Real-Time Comment Watcher (Polling)

If the user wants `@gemini` comments handled faster than the nightly dreaming pass, set up a recurring scheduled check on the wiki Doc (comment additions alone don't reliably fire file-edit triggers, so scheduled polling is the reliable pattern).

1. **Confirm cadence:** Ask the user how often to poll—suggest **every 15 minutes** for everyday use, or **every 1 minute** for short live testing (remind them to stop or slow it down afterward).
2. **Make the scheduled instruction self-contained:** Each scheduled run starts with a fresh context, so include the wiki's **exact Google Doc URL** directly in the recurring instruction rather than referring to "my wiki."
3. **Use this exact per-run behavior to avoid loops and double-edits:**
   - Read open comment threads on the wiki Doc.
   - Match only **open** threads addressed to `@gemini` (or `@ai`) that do **not** already have a reply from you (skip any thread with an existing `👀` acknowledgment or completion reply so overlapping runs never double-handle it).
   - Ignore comments not addressed to you. If there are no new unhandled comments, do nothing.
   - For each unhandled comment:
     1. Reply `👀` immediately (acts as a lock for overlapping runs).
     2. Apply the requested edit in the Doc cleanly, preserving tab structure and existing comment anchors.
     3. Reply in the same thread with a concise one-line summary of what changed.

Be concise throughout — in the doc and in chat.
