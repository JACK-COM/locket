# The project's files

## Naming

- Give every working document in a store or project one prefix from Locket's naming table: `locket help scan`, under `hook`, lists each prefix with what it holds and its end state. Locket refuses a new file in a project root whose name is off the table.
- If no prefix fits, ask the owner to add one to the table. Never invent one in a project.
- Every project has a summary and a conventions file. Create the others when the project needs them.
- When a file reaches its end state, move it to `archive/` in the same session. Close sweeps for stragglers. Locket skips `archive/`. Never put `ARCHIVE-` in a filename.

Two homes outside the table: the store's durable-context record holds audience, business model and transferable lessons; the project's rules directory holds what must load before a side effect (cwd traps, signing, release steps).

## Summary (`PROMPT-`)

- Hold what the project is, its status, the next priority, open items, and a pointer to every other project file. Keep it readable in two minutes.
- Keep a line only if a cold restart needs it. Move any other line to its owning file, or delete it.
- Leave out session history and any count another file derives; point at that file.
- Delete resolved items; never demote them to pointers.
- Compact it at session open, never at close.

## Conventions index (`SKILL-`)

- One line per task or area: what governs it (a rule, skill, brief, authority file or CSV `Area=` query), plus at most one warning to heed before opening it.
- State no facts. Cut a line that repeats its target; send a homeless fact through `settled-facts.md`.
- A conventions file not yet ported (`porting.md`) is still read whole and governs what only it states.

## IMPL

- Put the domain-depth class at the top (`SKILL.md`, Plan).
- Write phases that each end buildable, with one failure mode.
- Keep only open items. Check the code before trusting that a listed phase is open.

## SPEC

- Create one only for a body of fact no other file owns, one subject per SPEC.
- List it in the conventions index and the summary's pointers.
- Keep its decisions in it, never in rulings rows.
- Past a whole read, split it into `spec/`: one file per subject, plus an `INDEX.md` with the frame and one pointer line per file, listed under `index_files` in the project's Locket manifest.
- Where a README already covers the subject for its readers, the README is the authority.

## Sessions ledger (`HISTORY-`)

- Take the columns from `locket help scan`; Locket refuses an off-schema row. A store sets its own `area` values in its Locket manifest's `ledgers` entry; a ledger under another filename names the built-in in that entry's `extends`.
- Date each row to the closing event, as a UTC instant.
- Write what was done and where the detail lives, plus the repository, commit, issue and PR or MR (the most relevant of each, or empty).
- Write one row per repository touched, at close, for this session only. Do not wait for a commit to land.
- Later sessions may fill an empty field or fix a wrong value; never reword a row with hindsight.
- Gitignore HISTORY and BACKLOG at Enter unless the store says otherwise.
- Promote a BACKLOG item to next priority only when it is the actual next focus. Check a line against the code before quoting it as live.

## Rulings and claims (`RULINGS-`, `CLAIMS-`)

- Keep them at the repo root. Create each with its first row and register it under `sources` in the project's Locket manifest (`text` the first column, `label` `Area`).
- `settled-facts.md` decides what becomes a row; Locket enforces the columns.
- Use lowercase `Category` and `Area` keys. A new `Area` must rename, merge or retire an existing one, or house rows with no home. An `Area` naming one piece of work means the row belongs in that task's files.
- Give the summary at most one pointer line to each.
- Edit rows in place. Never regenerate the file, and never hand a ledger to a rewriter agent.

## Editing these files

Every file here but the CSVs is loaded whole, so rewrite a passage to state only what is now true; never append a correction. Run `locket find` before writing new material, and keep ledger material out.
