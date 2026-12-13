# Where a settled fact goes

Give each fact one home: where the mistake it prevents would be made. Every other mention points there. Split a passage holding several facts and place each.

## The questions, in order

Stop at the first yes:

1. **Would a future session act differently because of it?** If not, delete it.
   - Delete descriptions the code, tree or a tool already shows. Keep any instruction or trap inside one: "the map layer is the only MapKit importer" is a description; "do not import MapKit elsewhere, because X" is a ruling; "importing it elsewhere breaks Y" is a claim.
   - Delete how a fact was found and what it used to be.
   - Keep **state** (pending, blocked, next) in the task's files: the IMPL while planned, BACKLOG while parked, the summary when next. Delete it when the work closes. State is never a ruling or a claim.
2. **Does an authority already own it?** A project authority file (`files.md`) owns its whole subject, never as rows; a rule, skill, brief or ledger row can own a fact too. Confirm the owner holds it, move any remainder there, then delete the copy. If they disagree, settle which is true first.
3. **Can code carry it?** A lint, a schema constraint, an error message, a tool description, or a doc comment on the one construct it binds.
4. **Is it a constraint or a trap?** Go to the next section.
5. **Is it a procedure worth having when the task comes up?** Fold it into the skill or project brief it belongs with. Propose a new skill only for a procedure that generalizes; the store's owner rules on it.
6. **Otherwise** copy it verbatim into the project's review file (`files.md`) with what breaks if it goes, and leave it for the owner. Never default it to the conventions file.

## Constraints and traps

A **constraint** is a decision that could have gone otherwise ("the app shows no ads"). A **trap** is something true of the code, a platform, a tool or a service that a competent reader would not expect and would pay to rediscover. Stop at the first yes:

1. **About a platform's frameworks, toolchain or store (SwiftUI, StoreKit, Xcode, App Store Connect, Gradle, Play Console), and still true with the project's name deleted?** Home: the store's platform rule for that stack. Verify it, then propose the entry; the store's owner rules. With no such rule, continue.
2. **Needed by a developer with no agent to build, run or release?** Home: the README, indexed from the conventions file.
3. **Must it fire under any framing, or before a side effect (signing, a build bump, a release, a deploy, a migration, a cwd trap)?** Home: the project's rules directory (`.claude/rules/` under Claude Code).
4. **A constraint that outlives one task?** Home: a ruling row. Use the store's rulings ledger when it governs more than this project and the store keeps one; otherwise `RULINGS-<Project>.csv`. To apply a store ruling, point at its row; a local row adds only the project's consequence and names the row it extends. A decision about one task's content stays in that task's files.
5. **A trap in this project's code at more than one site, in a third-party service it calls, in a platform no store rule covers, or in its own external setup (signing identity, store record, OAuth client)?** Home: a row in `CLAIMS-<Project>.csv`, even for a service trap another project could hit. A non-trap is never a claim.

## Pointers

- Point from the work toward what it rests on: an IMPL at the authorities, rulings and claims it uses; a claim at the ruling it bears on; an authority file at a ruling only where a process decision binds it; a ruling only at the store ruling it extends. Nothing points at an IMPL.
- Name the target (file and section, or CSV and `Area=` query); never restate it.
- Point at this project or the store, never at a sibling project: a clone may lack it. Put a fact two projects need in the store. A record may mention a sibling as a fact, but must make sense without it.
