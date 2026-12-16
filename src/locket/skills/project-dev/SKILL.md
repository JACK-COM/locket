---
name: project-dev
description: >-
  How does a project session open, plan, work and close so the next cold start can resume? What do I read first in a project folder, how do I classify an IMPL, where does a settled fact go, and how does a new or older-format project enter? Load at the start of any session in a project folder, before drafting an IMPL, before porting a project, and at session close.
metadata:
  summary: Sets how a project session opens, plans and closes.
---

<!-- Ships with Locket (src/locket/skills/ in its repository): edit it there, never through an installed copy, which the next upgrade replaces. Locket is the one dependency: a skill points at a tool's help rather than restating its schemas. Every store file is optional; see "Missing files" below. -->

# project-dev: the project-session lifecycle

Enter once, then each session: **open → plan → work → close**. Open by reading the project's files; close by updating them, so the next session resumes from the files alone. The session summary holds current status; each settled fact moves to its one long-term home. A project without code reads "code" as its work product and skips repository and platform steps.

- **Project files:** `files.md` beside this file says what each holds and how a ledger row is written. Open it before creating a project file or writing to one whose rules are not in context.
- **Settled facts:** `settled-facts.md` names each fact's home.
- **Porting** a project kept in any other form, an older form of this skill included: `porting.md`.
- **Missing files:** the store (continuity file, rulings ledger, platform rules, other skills) may hold any of these or none. Skip a step whose file does not exist here. Never create a store file to satisfy a reference. Where a fact's store home is missing, use the nearest project home and say so.
- **Owner:** whoever directs the store, or the project where there is no store. The owner holds architectural authority; you implement inside the boundaries the owner sets.

## Enter (once per project)

1. If the project has records in another form, port it per `porting.md` in a supervised session of its own, before feature work.
2. Otherwise create, per `files.md`:
   - the summary, with a scope block: what must work first, what is deferred;
   - the conventions file, as an index;
   - the ledger, with its header row;
   - the durable-context record, and its router line in the store's continuity file.
   The rulings and claims files arrive with their first rows; the backlog arrives when parked items need one.
3. Verify platform conventions before the first plan.
4. Say in the summary that setup is complete.

## Open

1. Find the session summary in the project root.
   - None there: check that you are in the right folder. If you are, ask the owner whether to track it as a project. Run Enter only on a yes; on a no, leave this skill for the session. A missing summary can be deliberate.
   - A `Read` overflow on it: stop and report it, even when the prompt authorizes phase work.
2. Read the summary, then open the files its next priority touches. Where they contradict the summary, rewrite the summary in place before acting on it.
3. Run `locket audit` and `locket ledgers` from the project root, by shell or by Locket's MCP tools (`locket_*`), and retire any copy or off-schema row they list. Skip this step only where neither reaches Locket, and say so once.
4. Read the conventions file and the project's rules directory (`.claude/rules/` under Claude Code); once the target is known, read what the index names for it. Open the durable-context record only for a why question, and BACKLOG only when the summary or a scope question points to it.
5. State the project's status in one sentence and confirm the session's target before changing anything.

## Plan

Classify each IMPL and write the class at its top. The class sets the budget, not permission:

- **Compounds the moat:** domain expertise a generalist competitor would not think to add; what the target user tracks, fears and is audited on. Spend craft: enumerate edge cases, write copy carefully.
- **Maintains the product:** generic features, refactors, fixes, platform updates, polish. Make the minimum change; expand nothing adjacent.

## Work

The store's coding discipline and platform rules govern how code is written. Add:

- If another session is working in this repository, take your own `git worktree` on a branch.
- If the work is named by neither the summary nor an IMPL, say it is out of scope before building; if the owner directs it anyway, record the addition.
- When a fact settles, move it to its home then, not at close.

## Close

Run any build bump and required convention audit first.

1. Rewrite the summary: status, next priority, open items, pointers.
2. Write this session's ledger row per `files.md`, dated to the closing event. A ledger off the schema converts now per `porting.md`.
3. Move each settled fact out of the summary to its home; delete completed items; move any finished working document to `archive/`. Before deleting working files git doesn't track, commit or archive them (staging is not enough), or ask, unless the project's own process deletes them at this point.
4. Cut every line in BACKLOG and the summary for a defect this session fixed.
5. Where the project's state or lessons moved, update the store's continuity file and the durable-context record.
6. Run `locket graduated`, `links` and `across` and act on what they list.
