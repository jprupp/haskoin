---
name: notes
description: Read and keep the notes of Haskoin and its packages (.agents/notes, claude-notes, docs/claude). Use at the start of a task, and at its end when it took real effort to find something out or made a note wrong.
---
# Notes

Notes save the next session the research this session paid for.

| Where | What |
|---|---|
| [.agents/notes](../../notes/README.md) | the project as a whole |
| `claude-notes/README.md` of haskoin-core, haskoin-client, haskoin-indexer, haskoin-wallet | that package's code |
| `docs/claude/README.md` of haskoin-store | that package's code |

## Before the work

Read the index, then each file that it names for the task, before the code.

## At the end

- **Add** what took real effort to find out and would take it again. Ask what would have saved the most effort.
- **Where:** a feature's facts in its file, traps that any change can meet in `working.md` or `pitfalls.md`. A fact
  has one home. A new file gets a line in the index. A procedure that is a job of its own becomes a skill, written
  for any agent and any computer.
- **Leave out** what one `grep` shows, the story of a task, and what a README or module header already says.
- **Only what was checked,** in the code or in a run. The symptom or task first, then what to do. Name files and
  functions, not line numbers.
- **Upkeep:** fix or delete a note in the change that makes it wrong. Keep files short.
- **Rules** are not notes: they are in `AGENTS.md` and in the skills.
- These files are public: no server, path on one computer, key, request of a person or figure about money.
- Name each change to the notes in one line of your report.
