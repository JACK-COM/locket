# Running Locket in another agent host

This page is for you if you run Locket under an agent other than Claude Code, or if you are adding a host to Locket. It answers two questions: which of Locket's protections a given host can give you, and what it takes to get the rest.

Locket acts at two moments: when memory should reach the model before it decides, and when the model writes to memory. This page judges a host only on whether it lets Locket in at those moments. The host's tools, coding loop, and model are out of scope.

## Turn off the host's own memory

Locket can audit only the memory it sees. A host that keeps a memory of its own (a built-in memory file, skills it writes for itself, instructions it rewrites over time) runs a second store that no gate checks. Facts fork between the two, and the drift that follows has no visible cause.

Switch the host's memory off where it can be switched off. Claude Code's auto-memory is a setting. Check a host by running a session that learns a new fact, then listing what changed in the host's home folder (`~/.claude` on Claude Code) outside your memory directories: any new prose there is a second store.

A host's bundled skills and instructions compete with your memory in a milder way. When a bundled skill matches the prompt, the model may answer from it and never look in the store.

## Four levels

Each level names who decides when memory acts. A host reaches the highest level for which it provides every item.

### Pull

The model reaches the store with tools it chooses to call: `locket mcp` for any MCP client, or `locket find` from a shell.

Every MCP client reaches this level, Claude Desktop included (`locket install --desktop`; setup is in [INSTALL-locket.md](../src/locket/INSTALL-locket.md)). The write check is a tool too, `locket_check_before_write`, which the model calls only if its instructions tell it to. Memory acts only when the model thinks to look, so a fact whose existence it does not suspect stays unread.

### Push

The host puts memory in front of the model at fixed moments, without being asked.

1. **Session start.** The host runs a command and adds its output to the context.
2. **Prompt submit.** The host runs a command with the prompt text and adds its output beside the prompt. This is where recall by meaning arrives.
3. **Instruction files.** The host loads named files whole into the system prompt, and loads a path-scoped rule the first time a matching file is read.

### Gated write

A write into memory passes Locket's gate before it lands.

1. **A pre-tool hook that can block.** Before a file write, an edit, or a shell command runs, the host hands Locket the tool name and its arguments. It honours a refusal, showing the reason to the model, and passes advice through.
2. **A post-tool hook that can annotate.** After a tool runs, the host appends a command's output to the result the model sees.
3. **A transcript Locket can read.** The gate refuses a session's first sizeable new memory write until the session has run `locket find`, and it learns that from the transcript. A host whose transcript Locket cannot parse makes this check pass on every write, silently. Locket reads Claude Code's and Codex's transcripts; for any other host, a bridge has to write one in Claude Code's format.
4. **Session end.** The host runs a command when the session closes, with the transcript path, so `locket usage` can record the session.

### Curation at compaction

This level is optional, and no host Locket supports reaches it today. When the context fills, the host gives the store a chance to keep what is about to leave the window, rather than only summarising it into a window that ends with the session.

1. **An extension point at compaction**, where an extension can queue a turn of its own.
2. **A curation turn that writes through the gate**, so it is checked like any other write.
3. **One curation turn per compaction.** The curation turn reads files, which can fill the window again; an extension that queues a turn on every compaction loops. Queue once, and clear the flag when the host goes idle.

## Supported hosts

| Host | Level | Notes |
|---|---|---|
| Claude Code | Gated write | Locket's native protocol. Switch off auto-memory. |
| Codex | Gated write | Claude Code's event names; edits arrive as patches, and a refusal is a deny decision on stdout. `locket install` merges the hooks into Codex's `hooks.json`. |
| Hermes Agent | Partial gated write | Its own event names, and no channel for advice: a matched trigger row refuses the call once instead of advising. Hermes writes memory and skills of its own, which Locket cannot see. Hooks go into its `config.yaml` by hand. |
| Claude Desktop, other MCP clients | Pull | `locket mcp`. |

## Adding a host

Locket's hooks read Claude Code's payloads and answer in its protocol: exit 2 with the reason on stderr refuses, and stdout JSON carrying `hookSpecificOutput.additionalContext` advises. There are two ways to bring a host in.

- **An adapter**, under `src/locket/adapters/`, one row in `hosts.TABLE`. Use it when the host has its own hook configuration. It covers Locket's hooks only.
- **A bridge** is an extension written in the host's own extension API. It turns the host's events into Claude Code payloads and runs the commands in your `settings.json` unchanged, so it carries every hook you register, Locket's and your own. It can also write the transcript and drive curation. Use it when the host has an extension API rich enough for the levels above.

A bridge also has to mirror how Claude Code finds settings, or project-level hooks go missing with no error. The bridge has to:

- read hooks from both `settings.json` and `settings.local.json`, in the user directory and in the project's `.claude/`
- set `CLAUDE_PROJECT_DIR` to the project root
- skip any instruction file the host already loads itself, or the model reads it twice
- follow `@path` imports inside an instruction file, which Claude Code loads and most hosts do not
- run every hook on an event, and pass on every refusal and all advice, not only the first refusal
- run the session-start hooks again after a compaction, one that a person asks for included, and write a compaction line in the transcript, or reminders stay quiet about a skill the model no longer holds
- report a settings file it cannot parse, and a hook that ran past its time limit
- give the instruction files precedence over the host's own system prompt

The last point decides whether the agent behaves like itself. A host's default prompt carries its own identity line and style rules ("You are a coding assistant…", "Be concise"). Instruction files appended after it with no stated precedence load and can be quoted, yet the model weighs them as reference material. Claude Code states that the user's instructions override its defaults; a bridge should say the same, and drop the host's competing identity and style lines where its API allows.

Check in every launcher that the bridge loaded. In pi 1.11, a sandbox that hides the bridge's file leaves a session with no rules and no hooks, and pi exits 0 without a message.

### Example: pi

[pi](https://github.com/earendil-works/pi) 1.11 has an extension API that reaches every level, curation included. The mapping:

| Locket needs | pi event |
|---|---|
| Session start | `session_start`; add the output to the system prompt in `before_agent_start`, so it stands before the first prompt |
| Prompt submit | `input`, which can refuse a typed prompt with `{ action: "handled" }` or add to one typed while pi works; `before_agent_start`, which can add a message to a prompt that starts a run. Hold advice in pi's own queue, `sendMessage(…, { deliverAs: "nextTurn" })`, because a variable can lose it to a compaction or give it to the wrong prompt. Where advice joins the text of a typed message, put a space before the line break, or a bare `/skill:name` does not load |
| Pre-tool, can block | `tool_call`, returning `{ block, reason }` |
| Post-tool, annotate | `tool_result`, returning new content |
| Transcript | none in Claude Code's format; the bridge writes one, recording each tool call after its pre-tool hooks run |
| Turn end | `agent_before_settle`, which can add a message and return `continue: true` for one more request; guard it, or it loops |
| Session end | `session_shutdown` |
| Settle | `agent_settled`, which only notifies |
| Compaction | `session_compact`: run the session-start hooks again, then `sendUserMessage(…, { deliverAs: "followUp" })` for the curation turn. After a `/compact` that a person asked for, wait for `ctx.isIdle()` first, because pi drops a message sent before it finishes |
| Its own memory | none |

pi loads `AGENTS.md` and `CLAUDE.md` from the working directory and its parents. It names an MCP tool `mcp__<server>__<tool>`, as Claude Code does. A hook that matches that name runs for a direct call and for one made through code mode.

## Checking a host

Run each check in the new host with your own store.

1. **Push.** Start a session and ask what instructions and session-start context it was given. The answer should name your load list, and each instruction file should appear once.
2. **Scoped rules.** Read a file that a path-scoped rule matches, then ask whether the rule is now in context.
3. **Gated write.** Ask the model to append, word for word, a sentence that a memory file already holds. Locket should refuse, and the model should quote the refusal.
4. **Transcript.** In a fresh session, ask for a new memory write of a few hundred characters before any search. Locket should refuse until the session has run `locket find`.
5. **Project hooks.** In a project with its own `.claude/settings.json`, trigger one of its pre-tool hooks.

6. **Instructions in force.** Give the same open-ended task in both hosts, in a project whose records hold a discrepancy. Compare which procedures the agent loads before working, and whether it raises the discrepancy before answering.

The first five checks show that memory reaches the model and writes are gated. The sixth is the one a host's own system prompt can fail with every file loaded. In pi 1.5, a model with the same files in context retrieved well and still reasoned less carefully over what it retrieved. In pi 1.11, a different model showed no difference from Claude Code on two tasks, with three runs of each. That is a small test, so run this check with the model you will use.
