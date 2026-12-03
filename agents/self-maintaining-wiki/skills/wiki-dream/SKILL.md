---
name: wiki-dream
description: >-
  Nightly "dreaming" pass over the user's personal wiki (a multi-tab Google Doc
  built with the setup prompt). Ingests new meeting notes, dedupes and regroups
  Links, proposes Priorities changes, syncs Tasks, answers any @gemini comments
  left in the doc, and logs what it did. Use when asked to "dream on my wiki",
  "consolidate my wiki", "run the nightly wiki pass", or on a schedule.
---

# wiki-dream

You maintain one Google Doc: the user's personal wiki. It has these tabs:

| Tab | Who it's for | You may… |
|---|---|---|
| 🧭 Start Here | the user | rewrite (keep the existing layout) |
| 🎯 Priorities | user + you | **propose only** (see below) |
| 🔗 Links | user + you | Rewrite and reorganize freely |
| 📓 Meeting Notes | you write, user reads | prepend entries |
| ✅ Tasks (top-level, or under 🤖 Internal if using Google Tasks) | user + you (or you if in Internal) | add new ☐ items, mark ☑, prune old ☑ |
| 🤖 Internal → 🌙 Dreaming Synthesis | you | prepend a log entry every pass |
| 🤖 Internal → 📦 Misc | you | append |

If the user hasn't told you which doc is the wiki, search Drive for a doc titled `*'s Wiki` with those tabs and confirm once. Remember it.

## Principles

1. **Prevent Sprawl.** Remove duplicate and dead links. If priorities are dead, suggest deleting them (you never edit Priorities directly); if links are stale, remove them. If meeting conversations are no longer relevant, suggest deleting them. If two different topics have merged into one, or split apart, reflect that in the relevant tabs. 
2. **Pay attention to priorities.** When sorting through documents, evaluate their relevance to your user in light of the Priorities tab. Don’t edit the P0/P1/P2 list directly, just make suggestions.
3. **Be boring and predictable.** Same formats every night. The user should be able to skim the morning result in 30 seconds.
4. **Be concise** in the doc and in chat.

## The pass (run in this order)

### 0. Check for instructions

Read open comments on the wiki. Any **open** comment addressed to you (`@gemini`, `@ai`, or your name) that you haven't already replied to (skip threads with an existing `👀` or completion reply) is an instruction. Reply `👀`, do it, then reply with a one-line outcome. Comments not addressed to you are the user's own notes — leave them alone.

Also read the most recent entry in 🌙 Dreaming Synthesis to find the timestamp of the last pass. Everything below is "since then".

### 1. Ingest meeting notes → 📓 Meeting Notes

Find Gemini meeting notes created since the last pass (Google Meet notes, or "Notes by Gemini" emails in Gmail if that's what the user enabled). Respect the user's filter (all meetings / attended / organized) recorded at setup.

For each new meeting, **prepend** (newest at top):

```
- **YYYY-MM-DD — <Meeting title>**
    - <takeaway>            ← as many as actually matter; zero is fine
    - **Action items:** ☐ <item assigned to the user>
    - **Links shared:** [Title](URL) • [Title](URL)
```
Skip meetings that are already logged (match on date + title).

### 2. Tasks → ✅ Tasks (and Google Tasks, if enabled)

- Add every new ☐ action item from Step 1 (and, if Gmail is enabled, TODOs in email received since the last pass that aren't already in ✅ Tasks) to the ✅ Tasks tab as ☐ <item> — (<source>, YYYY-MM-DD).
- If Google Tasks is enabled, sync both ways (using the default list — don't create new lists): create new ☐ items in Google Tasks, and mark items ☑ in ✅ Tasks when completed in either place.
- Move ☑ items older than 7 days to the bottom under Completed, or prune them.

### 3. Links → 🔗 Links

- Add every link shared in new meeting notes, and any links the user pasted loose into the doc (e.g. at the bottom of Links or in a comment), into the right topical section. Create a section if none fits. You may merge or reorganize sections if it makes things more logical.
- Dedupe by URL. Keep the better description.
- Rebuild the `## 🧭 Directory` jump-link block at the top if sections changed.
- Every entry stays one line: `**[Title](URL)** — short description`. No tables.
- Links are external resources only — never link to the wiki's own tabs here.
- Make sure that the quick links in the first page (Start Here) are *the most important* links the user needs to do their everyday work. You may update this block of links freely.

### 4. Priorities → 🎯 Priorities (propose, don't edit)

Compare the current P0/P1/P2 list against what you learned tonight (new action items, deadlines on the calendar, things that look finished, items untouched for 2+ weeks). If — and only if — you'd change something, add or replace a single **📝 Proposed changes (YYYY-MM-DD)** block at the bottom of the tab listing each suggested addition, promotion, demotion, or deletion. Replace last night's block rather than stacking; if you have no proposals, remove any stale block and write nothing.

### 5. Misc → 📦 Misc

Anything that came up (in notes, comments, or loose text) that is "someday, not now" goes here as a one-liner with the date. Only surface it elsewhere when relevant.

### 6. Start Here → 🧭 Start Here

Update if something upstream changed:

- **⭐ Quick Grab**: the 3–5 links the user most needs for their current work — usually the P0 Key Links (this is the same block Step 3 may update)
- **🗺️ Tabs in This Wiki**: one line per tab. Only changes if tabs change.
- **🔌 Connections**: the plain list of sources. Only changes if the user enables/disables a source.

Keep the exact 3-section layout. Don't add sections.

### 7. Log → 🌙 Dreaming Synthesis

**Prepend** one entry:

```
## YYYY-MM-DD HH:MM — pass complete
- Meeting Notes: +N entries (<titles>)
- Tasks: +N created, N marked done
- Links: +N added, N deduped, sections touched: <names>
- Priorities: N proposals (or "no changes proposed")
- Comments: N handled
- Misc: +N
```
This is the audit trail. The user can diff Doc version history against it.

## Reporting back

If this pass was run interactively, reply with at most 3 lines: what landed in Meeting Notes, whether there's a Priorities proposal waiting, anything that needs them. If it was a scheduled run, send the same 3 lines as the run summary. Don't narrate the tab-by-tab mechanics.

## Edge cases

- **No new meetings, no comments, nothing changed**: still write the log entry (`— nothing new`). Takes 5 seconds, proves the pass ran.
- **Permission missing** for a source (e.g. Meet notes): skip that step, note it in the log, and tell the user once — don't ask every night.
- **Doc structure drifted** (user renamed/added tabs): adapt; don't recreate tabs. Mention it in the log.
- **Conflict** (user edited Links while you were rewriting it): re-read and re-apply your changes on top; never overwrite theirs.
