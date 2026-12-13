# Porting a store or project from any form

Use this to move existing agent memory (instruction files, a host's auto-memory, notes, decision logs, an older form of this skill) into this method without losing what it holds. Port in one supervised session before feature work: the store once, then each project. Subtract before adding. Move nothing until the owner approves where it goes.

## 1. Inventory

List what the agent reads, by how it reaches the agent:

- **Always loaded** (`CLAUDE.md`, `AGENTS.md`, a Cursor or Copilot rules file): file by file, with sizes.
- **The owner's own texts**, folder by folder, with counts: loaded on demand (path-scoped rules, skills), looked up (logs, decision records, CSVs) or never opened.
- **Texts someone else maintains** (bundled skills, plugin rules): one line per source, with a count and what their descriptions add to the always-loaded set. Move none of them.
- **Memory the host writes itself:** no write check sees it, so read it at every close.

The owner reviews the inventory; it is the plan.

## 2. The store

1. Type every surface: loaded whole (rewrite in place), queried (append) or holding space (unique entries). Record the type where the store's checks read it.
2. Find every fact stated in more than one file, in this store and any other on the host. Keep one home; make the rest pointers.
3. Cut the always-loaded set to what must hold before the first decision. Move the rest to the cheapest home still loaded when the mistake would be made: a path-scoped rule, a skill, a rulings row.
4. Relieve each surface past a whole read, in a pass of its own.

## 3. Each project

1. Delete what the code has overtaken: plans whose phases shipped (check the code) and generated tree inventories. Send a layout rationale the code does not state through `settled-facts.md` first.
2. Create the summary from current state per `files.md` if none exists.
3. Convert history kept off the schema (a HISTORY `.md`, a summary section, a session changelog, a CSV in other columns): archive it verbatim under `archive/`, start the ledger with the schema's header, and migrate only the two newest entries as rows. Keep a CSV's name if links depend on it.
4. Drain notes files, agent-facing README sections and old summaries by destination, never by trimming:
   - history → archive;
   - audience and business model → the durable-context record, folding in only what is new;
   - parked work → BACKLOG;
   - decisions → `RULINGS-<Project>.csv`;
   - sourced facts → `CLAIMS-<Project>.csv`;
   - anything else → `settled-facts.md`.
   Status, next priority and live defects stay in the summary.
5. Run each conventions or rules file through `settled-facts.md` passage by passage, in a disposition table the owner reviews before anything moves. Fix a wrong rule before rehoming it. Repoint every inbound reference to a passage that leaves, in code and other hosts' skills too. What stays is the index. A generic skill copied in at inception gives its project-specific residue to `settled-facts.md` and retires. Classify any file `files.md` does not name before merging into it.
6. Cut the project's agent instructions file to what is true of this project alone, pointing at this skill for the file rules.
7. Check the project, the host's memory and the store for facts stated twice, and retire each to one home. Then check ledgers against their schema, staged entries already in a durable file, links to missing files and surfaces past a whole read. Read every finding.

A project already under an older form of this skill skips steps 2 and 4 where its files match `files.md`.

## 4. Rewriting and done

- Rewrite each loaded-whole file in a pass of its own, delegated where the store has a rewriter agent. Copy it first, diff the result, and account for every removed line.
- Edit a ledger row by row; never rewrite it.
- The port is done when every owner-maintained text has a type and one home, and the last run of every step-7 check is clean or each finding has the owner's ruling. Say so in the summary.
