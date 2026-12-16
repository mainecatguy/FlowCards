# FlowCards

FlowCards helps you batch review agent-written specifications and plans while managing their state with a kanban board.
Annotate, edit, give feedback and answer questions on individual cards, in large batches to waste less of your time (and
agent context), with deltas and read/unread markers.

## How it works

Your cards are markdown files. Each state you manage is a folder, and a card changes state when its file moves from one
folder to another. FlowCards shows them as a kanban board, but a card is only one line: its subject, like an email.

- **Board.** One column per state. Drag a card to another column to send it there. Click a column's name, or a tab at the
  top, to view a single state, tick cards and send them from there.
- **Sending.** With fewer than 5 states, every other state gets a button. With more, use "Send to...". If you set a rejected
  state, there is also a Reject button. Every send shows an Undo button for 15 seconds, and undo moves the card back.
  Unanswered questions don't stop a send.
- **Read and unread.** "Mark read" marks the whole card read: its lines turn green. Click a line number to mark one line.
  When the card changes later (say your agent applied your feedback), only the changed lines are unread again, and the lines
  you read before stay green. So you only reread what changed.
- **Changes.** "Show changes" shows what changed since you last pressed Mark read. It's hidden by default. Mark read resets it.
- **Annotate (the default).** Click a line, shift-click or select text to take in more lines, and type a comment.
- **Thread.** At the bottom of each card is a small forum thread for the whole card. Post a comment or question there, and
  your agent posts its replies to the same thread, so you see its answers on the card instead of only in chat.
- **Unread responses.** This tab lists the cards with something new for you: a reply in the thread you haven't seen, or
  lines that changed after you read the card (marked lines read, or edited it) and that you haven't read since. A card you
  never read is listed only for a reply. Opening a card shows its replies, so they count as seen; reading the changed lines
  (or Mark read) clears the rest.
- **Edit.** The Edit button lets you change the card's text yourself. If the file changed on disk while you were editing,
  FlowCards won't overwrite it and tells you.
- **Questions.** Each item listed under `Questions:` in a card gets an answer box. Ask as many as you want.
- **One pass for your agent.** Everything you do is saved as you type, and all of it, for every card, is collected in
  `.flowcards/pending.md` in your project. When you're done, tell your agent to apply your FlowCards feedback.

Keys: `j`/`k` next and previous card, `r` mark read, `Esc` close.

## Getting started

See [SETUP.md](SETUP.md). Your agent follows [AGENT-SETUP.md](AGENT-SETUP.md).

To try it on the example project first:

```
python flowcards.py window --project examples/demo-project
```

`window` opens the board in a window of its own (Microsoft Edge or Chrome in app mode, no address bar). Its server
picks a free port by itself and stops when you close the window. Start it with `pythonw` instead of `python`, or from
a shortcut that does, and no console window opens either. Starting it again while it is open opens another window on
the same board. Plain `python flowcards.py --project ...` (the `serve` command) is the old way: a server that runs
until you press Ctrl+C, at the address it prints.

(It writes its own data into `examples/demo-project/.flowcards/`. Copy the folder first if you want to keep it clean.)

## Requirements

Python 3.8 or later. Nothing else: no packages, no build step. It runs on your own computer and only listens on
`127.0.0.1`.

## Files

| Path | What it is |
|---|---|
| `flowcards.py` | The program: a small local web server, and the `window`, `check`, `pending`, `applied`, `thread` and `reply` commands. |
| `appwindow.py` | The `window` command: the app window, and stopping the server when it closes. |
| `static/` | The page. |
| `scripts/folder_cards.py` | Ready-made list and move scripts for projects where each state is one folder. |
| `examples/demo-project/` | A small project to try it on. |
| `tests/test_flowcards.py` | Tests: `python tests/test_flowcards.py` |
| `tests/test_window.py` | Windows test of the `window` command. It opens and closes real windows. |
