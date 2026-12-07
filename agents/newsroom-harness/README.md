# Glowworm Newsroom

![Glowworm Newsroom Headquarters](./assets/glowworm_newsroom_hq.gif)

**A newsroom for your AI agents.** Drop in a rough draft, pick a voice, and let our cozy little publishing office turn it into a crisp, human-grade article.

---

## Download and install

Per the [`devrel-demos` README](../../README.md), you can download just this folder without cloning the entire repository using [giget](https://github.com/unjs/giget):

```bash
npx -y giget@latest gh+git:GoogleCloudPlatform/devrel-demos/agents/newsroom-harness ~/.gemini/config/plugins/glowworm
chmod +x ~/.gemini/config/plugins/glowworm/bin/glowworm ~/.gemini/config/plugins/glowworm/bin/glowworm-mcp
```

Enable **Glowworm Newsroom** in Antigravity's Plugins Manager (or reload plugins), then jump into Step A below.

---

## Step A: Open the Newsroom

In any chat, just say:

> **"Load the Glowworm Newsroom"**

The newsroom HQ will pop right up in your chat with a quick 3-step form.

---

## Step B: Polish your article

![Glowworm Newsroom Intake Form](./assets/newsroom_intake.jpg)

1. **Drop in your draft:** Drag and drop a file onto the desk, or paste a Google Doc link.
2. **Pick your voice:** Choose **Executive**, **Technical**, or a **50/50 Blend**.
3. **Choose where it goes:** Pick **Yes** to publish the finished story into a brand-new `(glowworm)` tab in your Google Doc (your original stays completely untouched!), or **No** to read it right in chat.

Send your message, grab a coffee, and let the newsroom desks fact-check, polish, and grade your draft until it earns a **B+ or better**.

---

## Step C: Review your article

When your draft clears **B+ or better** on both **Trust** and **Writing**, the newsroom shows your final scores and provides an **Open Google Doc →** button:

![Glowworm Newsroom Ready to Publish Dashboard](./assets/newsroom_press_ready.png)

- **View your polished draft:** Click **Open Google Doc →** (or use the link in chat) to open your new `<Tab Name> (glowworm)` tab. Your original draft stays untouched.
- **Request tweaks:** In the Google Doc you just opened, leave comments directly on the `(glowworm)` tab, then, back in the newsroom, tell your agent **"pull my comments"** for another pass.

![Leaving a comment in Google Docs and asking Antigravity to pull comments](./assets/newsroom_comment_loop.png)

---

## Step D: Close the Newsroom

When you're finished for the day, just say:

> **"Leave the Glowworm Newsroom"**

The newsroom closes cleanly for that chat, and your work stays neatly filed away for next time.

---

## Bonus: Use your favorite articles in the Glowworm rubric

Want the newsroom to match your own team's house style? Share links to a few of your favorite published articles in chat and ask your agent to calibrate [references/executive-arc.md](./references/executive-arc.md), [references/technical-arc.md](./references/technical-arc.md), or [references/critic-rubric.md](./references/critic-rubric.md). Glowworm adapts its rubric to the voices you love.

---

## Under the hood

What makes Glowworm Newsroom different from a basic writing prompt? Four building blocks work together inside your chat:

- **Facts:** Every claim, metric, quote, and prohibition from your draft and research links is saved as a structured cut tied back to its exact source span. Glowworm verifies those facts deterministically so numbers, qualifiers, and key phrases don't get hallucinated or quietly dropped during rewrites.
- **Memory:** Each article keeps its own local ledger of facts, protected voice anchors, and review history, scoped strictly to the chat where you opened the newsroom. You can work on separate articles in parallel across chats, pause and resume anytime, and promote recurring house-style preferences into shared office rules.
- **Plugins:** Glowworm ships as a self-contained Antigravity plugin bundling an interactive 16-bit Newsroom app, editorial voice blueprints, two writer-blind critic subagents (Technical Chair + Writing Chair), and native Google Docs support that writes to a clean `(glowworm)` tab while keeping your original draft and open comments intact.
- **Subharness:** Instead of relying on an agent to remember instructions across long sessions, four native Antigravity lifecycle hooks enforce the newsroom automatically: pinning active facts and prohibitions before each turn, hard-blocking edits to original Google Doc tabs or forbidden terms, auto-linting every saved draft, and holding the finish line until both **Trust** and **Writing** clear **B+**.

Want the full technical deep dive and architecture diagram? Read [docs/architecture.md](./docs/architecture.md).

---

*Apache License 2.0 (see [LICENSE](./LICENSE)).*
