#!/usr/bin/env python3
"""Ready-made list and move scripts for projects where each state is one folder of .md cards.

Each state in .flowcards/config.json gets a "folder" (relative to the project):

    {"name": "refinement", "folder": "cards/refinement"}

Then use, in config.json:

    "list_command": ["python", "<FlowCards>/scripts/folder_cards.py", "list"],
    "move_command": ["python", "<FlowCards>/scripts/folder_cards.py", "move", "{card}", "{state}"]

Contract (any script you write instead must do the same):
- list: print JSON {"states": [{"name": "...", "cards": ["path", ...]}]}. Paths are relative to the project, or absolute.
- move <card> <state>: move the card; exit 0 and print its new path as the last line of stdout. On a refusal, exit
  non-zero and print the reason on stderr (FlowCards shows it to the user).
Both run with the project folder as the current folder.
"""
import json
import os
import shutil
import sys
from pathlib import Path


def config():
    project = Path(os.environ.get("FLOWCARDS_PROJECT") or ".").resolve()
    with open(project / ".flowcards" / "config.json", encoding="utf-8") as f:
        return project, json.load(f)


def main(argv):
    project, cfg = config()
    folders = {s["name"]: s.get("folder") for s in cfg["states"]}
    if argv[:1] == ["list"]:
        states = []
        for name, folder in folders.items():
            d = project / folder if folder else None
            cards = sorted(p.relative_to(project).as_posix() for p in d.glob("*.md")) if d and d.is_dir() else []
            states.append({"name": name, "cards": cards})
        print(json.dumps({"states": states}, indent=1))
        return 0
    if argv[:1] == ["move"] and len(argv) == 3:
        card, state = project / argv[1], argv[2]
        if not folders.get(state):
            print(f"State '{state}' has no folder in .flowcards/config.json", file=sys.stderr)
            return 1
        if not card.is_file():
            print(f"No card at {argv[1]}", file=sys.stderr)
            return 1
        dest_dir = project / folders[state]
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / card.name
        if dest.exists():
            print(f"{dest.relative_to(project).as_posix()} already exists", file=sys.stderr)
            return 1
        shutil.move(str(card), str(dest))
        print(dest.relative_to(project).as_posix())
        return 0
    print("usage: folder_cards.py list | move <card> <state>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
