# FlowCards: instructions for the user's coding agent

The user asked you: "Set up FlowCards for me and give me a link." This file is what you need. Read it all first.

## What FlowCards needs from the project

1. **The states the user manages.** Each state is a folder (or several folders) of `.md` cards. A card changes state when its
   file moves between folders. Ask the user which states they want on the board if you can't tell from the project.
2. **A list script** that prints the cards in each state.
3. **A move script** that moves one card to a state.
4. **Questions** in cards are listed under a line `Questions:` (the label can be changed in the config). Each list item under it
   is one question, and gets an answer box. Card writers can ask as many as they want.

If the project already moves cards with its own tool (a tracking script that renames cards, rebuilds lists, checks rules),
make the move script call that tool, so FlowCards follows the project's rules. If the project has no system yet and each state
is one folder, use the ready-made `scripts/folder_cards.py` and skip writing scripts.

## The config: `<project>/.flowcards/config.json`

```json
{
  "title": "My project",
  "states": [
    {"name": "refinement", "label": "Refinement", "folder": "work/refinement"},
    {"name": "planning",   "label": "Planning",   "folder": "work/planning"},
    {"name": "todo",       "label": "Todo",       "folder": "work/todo"},
    {"name": "rejected",   "label": "Rejected",   "folder": "work/rejected", "hidden": true}
  ],
  "list_command": ["{python}", "{flowcards}/scripts/folder_cards.py", "list"],
  "move_command": ["{python}", "{flowcards}/scripts/folder_cards.py", "move", "{card}", "{state}"],
  "question_label": "Questions:",
  "reject_state": "rejected",
  "undo_seconds": 15,
  "send_buttons_below": 5,
  "poll_seconds": 4,
  "port": 8765
}
```

| Key | Meaning |
|---|---|
| `states` | In board order. `name` is what the scripts use, `label` is what the user sees. `hidden: true` keeps a state off the board (for an archive) while cards can still be sent there. `folder` is only read by `folder_cards.py`; FlowCards ignores it. |
| `list_command`, `move_command` | A list of arguments (no shell), or one string (run through the shell). Placeholders: `{card}` (card path relative to the project), `{state}`, `{project}`, `{flowcards}` (the FlowCards folder), `{python}` (the Python running FlowCards). Both run with the project as the current folder, and also get `FLOWCARDS_PROJECT`, `FLOWCARDS_CARD` and `FLOWCARDS_STATE` in the environment. |
| `question_label` | The line that starts a card's questions. Markdown around it (`**Questions:**`, `## Questions:`) is fine. |
| `reject_state` | Where the Reject button sends cards. `null` hides the button. What "rejected" means is the project's choice: for example, the move script can archive the card. |
| `undo_seconds` | How long the Undo button stays up after a send. |
| `send_buttons_below` | With fewer visible states than this, each state gets a send button; otherwise a "Send to..." menu. |
| `priorities` | Default `["high", "medium", "low"]`. Each column lists cards by the value of their first line that starts with `Priority:` (case and markdown ignored; text from a `(` on is ignored), in this order. Cards with no such line, or a value not listed, come last. Within one priority, cards keep the list script's order, so a project whose cards have no priorities is listed as before. |

## The script contract

**List:** print JSON to stdout, exit 0:

```json
{"states": [{"name": "refinement", "cards": ["work/refinement/a.md", "work/refinement/b.md"]},
            {"name": "todo", "cards": ["work/queue/lane1/01.x.md", "work/queue/lane2/01.y.md"]}]}
```

Paths are relative to the project, or absolute inside it. A state made of several folders is listed as one state. A state the
board does not need to show (an archive) can be left out.

**Move:** `move <card> <state>`. Move the card, and anything else the project needs to do on a move (renaming, rebuilding
lists). On success, exit 0 and print the card's new path as the **last line** of stdout. If the move isn't allowed, exit
non-zero and print the reason on stderr: FlowCards shows it to the user and the card stays where it is. Undo calls the same
script to move the card back to its old state, so moves in both directions must work.

FlowCards does nothing else on a move. Anything that should happen when a card reaches a state (telling an agent about it,
for example) belongs in the move script or the project's own tools.

## Check it, start it, give the link

```
python <FlowCards>/flowcards.py check --project <project>
```

prints the number of cards in each state, or the problem. Then start it:

```
python <FlowCards>/flowcards.py window --project <project>
```

It opens the board in a window of its own, on a free port it picks itself, and stops when the user closes the window.
Give the user a shortcut that starts it with `pythonw.exe` (no console window), for example one whose target is:

```
"C:\path\to\pythonw.exe" "C:\path\to\FlowCards\flowcards.py" window --project "C:\path\to\project"
```

Without Edge or Chrome, use `flowcards.py serve --project <project>` instead: it serves `http://127.0.0.1:8765/`
(the `port` in the config, or the next free one) until Ctrl+C.

## What goes in `.flowcards/`

| Path | What it is |
|---|---|
| `config.json` | The config above. |
| `index.json` | Which card id each card path has. |
| `cards/<id>/state.json` | Read marks, the delta's starting version, and the card's past paths. |
| `cards/<id>/versions/<n>.md` | Each version of the card text FlowCards has seen. The delta and the read marks come from these. |
| `feedback/<id>.json` | The user's annotations, answers, edits and sends for one card, not yet applied. |
| `feedback/applied/` | Feedback that has been applied, kept so nothing is lost. |
| `threads/<id>.jsonl` | Each card's thread, one post per line, oldest first. Kept when feedback is applied. |
| `pending.md`, `pending.json` | All unapplied feedback for every card, in one file. |
| `moves.log` | Every move FlowCards made, and its result. |

Read marks are one person's, so suggest the user adds this to the project's `.gitignore` and commits only the config:

```
.flowcards/*
!.flowcards/config.json
```

## Applying the user's feedback

When the user says they're done reviewing, read `<project>/.flowcards/pending.md` (or `pending.json`). It has every card with
feedback: the card's path, its sends, a comment on the whole card, each annotation with the quoted lines it was made on, each
question with its answer, and any edits the user already saved to the card. Apply it all in one pass. Then mark each card's
feedback applied:

```
python <FlowCards>/flowcards.py applied --project <project> <card id or path> [...]
python <FlowCards>/flowcards.py applied --project <project> --all
```

When you change a card, the user sees only your changed lines as unread next time, so change only what the feedback asks for.
Re-wrapping a paragraph makes every re-wrapped line unread.

## Replying to the user on a card

Each card has a thread at its bottom. The user's new posts are in `pending.md` under "Thread", and the user sees your replies
on the card in FlowCards (and the card shows up in their "Unread responses" tab). Answer a question or comment there, rather
than only in chat:

```
python <FlowCards>/flowcards.py reply --project <project> <card id or path> "Your reply."
python <FlowCards>/flowcards.py reply --project <project> <card id or path> --file reply.md
python <FlowCards>/flowcards.py reply --project <project> <card id or path> -        (reads the reply from stdin)
```

The card can be its id, its current path, or a path it had before a move. `--name` changes the name shown on the post
(default `Claude`). To read a card's whole thread:

```
python <FlowCards>/flowcards.py thread --project <project> <card id or path>
```

Both work whether or not FlowCards is running. Replying does not mark feedback applied; run `applied` for that as before.
