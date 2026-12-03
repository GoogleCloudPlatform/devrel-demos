# Google Docs Personal Wiki

**A personal hub that keeps track of your priorities, links, and TODOs in one central, self-updating Google Doc.**

## Why

Everyone has the same mess: notes in Meet, links in Chat, priorities in their head, tasks in three places. Most "AI note" tools solve it by adding a fifth place. This solves it the other way: **one Google Doc**, owned by you, where the agent does the filing. You never prompt it to stay organized. You skim it in the morning, leave comments when you want something changed, and get on with your day.

## How It Works

Gemini Agent searches connected surfaces (Gmail, Calendar, Tasks, Drive, Meet) to find your priorities, to dos, frequently referenced links, and more. It organizes them in one single “wiki” doc that’s organized and updated nightly. This way everything you need is available right when you need them. 

---

## Setup (≈10 minutes)

You can follow the steps individually, or paste the raw link to [`prompts/setup-wiki.md`](https://raw.githubusercontent.com/GoogleCloudPlatform/devrel-demos/main/agents/self-maintaining-wiki/prompts/setup-wiki.md) into Gemini Agent (note: `github.com/.../blob/main/...` URLs may be blocked from crawling, so use `raw.githubusercontent.com` links when pointing an agent directly). Step 2 still requires manually uploading the skill file under **Skills**.

### 1. Build the wiki from scratch

Open a new Gemini conversation and paste the contents of [`prompts/setup-wiki.md`](prompts/setup-wiki.md) ([raw](https://raw.githubusercontent.com/GoogleCloudPlatform/devrel-demos/main/agents/self-maintaining-wiki/prompts/setup-wiki.md)).

Gemini will:

1. Show you a connections checklist (Drive/Docs required; Meet notes, Calendar, Tasks, Gmail optional) and ask for permission for anything it doesn't have yet.
2. Ask for the wiki's name and whether to deduce your priorities or let you dictate them.
3. Ask which meetings to log.
4. Create the Doc and all tabs, seed them, and send you the link with a 3-line summary.

### 2. Install the dreaming skill

Upload [`skills/wiki-dream/SKILL.md`](skills/wiki-dream/SKILL.md) ([raw](https://raw.githubusercontent.com/GoogleCloudPlatform/devrel-demos/main/agents/self-maintaining-wiki/skills/wiki-dream/SKILL.md)) under **Skills** in Gemini.

Then, in a conversation, point it at your Doc once:

> Use the wiki-dream skill. My wiki is `<paste Doc link>`. Run a pass now.

### 3. Schedule it

> Run the wiki-dream skill on my wiki every night at 11pm.

Now go to bed.

### 4. (Optional) Steer from the margin

Leave a comment anywhere in the Doc that starts with `@gemini`:

- *"@gemini this link is dead, drop it"*
- *"@gemini promote the launch deck to Quick Grab"*
- *"@gemini log the Tuesday design review even though I didn't attend"*

The next dreaming pass replies 👀, does it, and replies with the outcome. Comments **without** `@gemini` are ignored — they're your notes.

**Want faster replies than waiting for the nightly pass?** Optionally, set up a scheduled poll (e.g., every 5 or 10 minutes) to check for `@gemini` comments during the day:

> Check my wiki `<paste Doc link>` every 10 minutes for new `@gemini` comments. If there are any, reply 👀, make the requested edit, and reply with the outcome. Ignore comments without `@gemini`.

