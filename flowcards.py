#!/usr/bin/env python3
"""FlowCards: batch review of markdown cards on a kanban board.

Standard library only. Run:  python flowcards.py --project <your project>
See README.md, SETUP.md and AGENT-SETUP.md.
"""
import argparse
import datetime
import difflib
import hashlib
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

VERSION = "0.1.0"
HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"

DEFAULT_CONFIG = {
    "title": "",
    "states": [],               # [{"name": "refinement", "label": "Refinement", "hidden": false}]
    "list_command": None,       # ["python", "scripts/list_cards.py"]
    "move_command": None,       # ["python", "scripts/move_card.py", "{card}", "{state}"]
    "question_label": "Questions:",
    "reject_state": None,       # state the Reject button sends to; null hides the button
    "undo_seconds": 15,
    "send_buttons_below": 5,    # fewer states than this: one button per state; otherwise "Send to..."
    "poll_seconds": 4,
    "port": 8765,
    "similarity_threshold": 0.6,
    "command_timeout": 120,
    # Each column lists cards by their "Priority:" line, in this order; cards without one (or with a value not
    # listed here) come last. Within one priority, cards keep the list script's order.
    "priorities": ["high", "medium", "low"],
}


class FlowCardsError(Exception):
    pass


def now_iso():
    return datetime.datetime.now().isoformat(timespec="seconds")


def read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def load_config(project, config_path=None):
    path = Path(config_path) if config_path else Path(project) / ".flowcards" / "config.json"
    if not path.exists():
        raise FlowCardsError(f"No config at {path}. See AGENT-SETUP.md.")
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(read_json(path, {}))
    if not cfg["states"]:
        raise FlowCardsError("config.json has no states.")
    for s in cfg["states"]:
        s.setdefault("label", s["name"])
        s.setdefault("hidden", False)
    if not cfg["list_command"] or not cfg["move_command"]:
        raise FlowCardsError("config.json needs list_command and move_command.")
    return cfg


# ---------------------------------------------------------------- text helpers

def split_lines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def text_hash(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def carry_read(old_lines, old_read, new_lines, mark_changed=False):
    """Carry read marks from old lines to new lines. Unchanged lines keep their mark;
    changed or new lines are unread (or read, when mark_changed: the user wrote them)."""
    out = [mark_changed] * len(new_lines)
    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                out[j1 + k] = bool(old_read[i1 + k]) if i1 + k < len(old_read) else False
    return out


def line_delta(old_lines, new_lines):
    """Rows for the delta view: {"op": "same"|"add"|"del", "text", "line"} (line = index in new, or None)."""
    rows = []
    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            rows += [{"op": "same", "text": new_lines[j1 + k], "line": j1 + k} for k in range(j2 - j1)]
            continue
        rows += [{"op": "del", "text": old_lines[i], "line": None} for i in range(i1, i2)]
        rows += [{"op": "add", "text": new_lines[j], "line": j} for j in range(j1, j2)]
    return rows


def subject_of(lines, fallback):
    for line in lines:
        s = line.strip()
        if s.startswith("#"):
            return s.lstrip("#").strip() or fallback
    for line in lines:
        if line.strip():
            return line.strip()
    return fallback


_PRIORITY_RE = re.compile(r"^[\s*_>-]*priority[*_]*\s*:[*_]*\s*([^(]*)", re.IGNORECASE)


def priority_of(lines):
    """The value of the card's first line that starts with "Priority:", lower case, or None.
    "**Priority:** Very high (my guess)" gives "very high"."""
    for line in lines:
        m = _PRIORITY_RE.match(line)
        if m:
            value = " ".join(re.sub(r"[*_`.,;]", " ", m.group(1)).split()).lower()
            return value or None
    return None


def priority_rank(priority, order):
    """Sort key: the priority's place in `order`; cards with none (or a word not in `order`) after all of them."""
    try:
        return order.index(priority)
    except ValueError:
        return len(order)


_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")


def _plain(line):
    return re.sub(r"[*_#>`]", "", line).strip()


def parse_questions(lines, label="Questions:"):
    """Items under each line labelled `label` (e.g. "Questions:"). Each list item, with its indented
    continuation lines, is one question. Text after the label on the same line is a question too."""
    lab = label.strip().rstrip(":").strip().lower()
    out = []
    i = 0
    n = len(lines)
    while i < n:
        p = _plain(lines[i])
        if not p.lower().startswith(lab + ":"):
            i += 1
            continue
        rest = p[len(lab) + 1:].strip()
        if rest:
            out.append({"line": i, "end": i, "text": rest})
        i += 1
        base = None
        cur = None
        while i < n:
            line = lines[i]
            if not line.strip():
                # a blank line ends the section unless a list item or indented line follows
                j = i + 1
                while j < n and not lines[j].strip():
                    j += 1
                if j < n and (_LIST_RE.match(lines[j]) or (cur and lines[j][:1].isspace())):
                    i += 1
                    continue
                break
            if line.lstrip().startswith("#"):
                break
            m = _LIST_RE.match(line)
            indent = len(line) - len(line.lstrip())
            if m and (base is None or indent <= base):
                base = indent if base is None else base
                cur = {"line": i, "end": i, "text": m.group(3).strip()}
                out.append(cur)
            elif cur and (indent > (base or 0) or m):
                cur["end"] = i
                cur["text"] += " " + (m.group(3).strip() if m else line.strip())
            else:
                break
            i += 1
    return out


# ---------------------------------------------------------------- store

class Store:
    """Everything FlowCards keeps lives in <project>/.flowcards/."""

    def __init__(self, project, config):
        self.project = Path(project).resolve()
        self.cfg = config
        self.root = self.project / ".flowcards"
        self.cards_dir = self.root / "cards"
        self.fb_dir = self.root / "feedback"
        self.applied_dir = self.fb_dir / "applied"
        self.threads_dir = self.root / "threads"
        for d in (self.cards_dir, self.applied_dir, self.threads_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.index = read_json(self.root / "index.json", {"paths": {}})
        self.card_state = {}      # rel path -> state name, from the last listing
        self.undo = {}            # move id -> batch
        self.states = {s["name"]: s for s in config["states"]}

    # ---- paths
    def rel(self, p):
        p = Path(str(p).strip().strip('"'))
        if not p.is_absolute():
            p = self.project / p
        p = Path(os.path.normpath(str(p)))
        try:
            return p.relative_to(self.project).as_posix()
        except ValueError:
            raise FlowCardsError(f"Card path is outside the project: {p}")

    def abs(self, rel):
        return self.project / rel

    def save_index(self):
        write_json(self.root / "index.json", self.index)

    # ---- card state
    def card_path(self, cid):
        return self.cards_dir / cid

    def load(self, cid):
        st = read_json(self.card_path(cid) / "state.json", None)
        if st is None:
            raise FlowCardsError(f"Unknown card {cid}")
        # Fields added with threads; cards saved before them get their defaults.
        st.setdefault("ever_read", any(st["read"]))       # the user has marked something read on this card
        st.setdefault("fresh", [False] * len(st["read"]))  # lines changed by someone else after the user read the card
        st.setdefault("thread_seen", 0)                    # thread posts the user has seen
        if len(st["fresh"]) != len(st["read"]):
            st["fresh"] = (st["fresh"] + [False] * len(st["read"]))[:len(st["read"])]
        return st

    def save(self, st):
        write_json(self.card_path(st["id"]) / "state.json", st)

    def version_text(self, cid, n):
        if not n:
            return None
        p = self.card_path(cid) / "versions" / f"{n}.md"
        return p.read_text(encoding="utf-8") if p.exists() else None

    def new_card(self, rel):
        while True:
            cid = secrets.token_hex(4)
            if not self.card_path(cid).exists():
                break
        st = {"id": cid, "path": rel, "paths": [rel], "hash": None, "mtime": None, "version": 0,
              "baseline": 0, "read": [], "fresh": [], "ever_read": False, "thread_seen": 0, "first_seen": now_iso()}
        self.card_path(cid).mkdir(parents=True, exist_ok=True)
        self.save(st)
        self.index["paths"][rel] = cid
        return st

    def set_path(self, st, rel):
        old = st["path"]
        if self.index["paths"].get(old) == st["id"]:
            del self.index["paths"][old]
        self.index["paths"][rel] = st["id"]
        st["path"] = rel
        if rel not in st["paths"]:
            st["paths"].append(rel)
        self.save(st)
        self.save_index()
        fb = self.feedback(st["id"], create=False)
        if fb is not None:
            fb["path"] = rel
            self.save_feedback(fb)

    def refresh(self, cid, mark_changed=False, force=False):
        """Bring a card up to date with its file. New text becomes a new version, and read marks carry over."""
        st = self.load(cid)
        path = self.abs(st["path"])
        try:
            stat = path.stat()
        except FileNotFoundError:
            return st
        mt = [stat.st_mtime_ns, stat.st_size]
        if not force and st.get("mtime") == mt and st["hash"]:
            return st
        text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        h = text_hash(text)
        st["mtime"] = mt
        if h != st["hash"]:
            old = self.version_text(cid, st["version"])
            new_lines = split_lines(text)
            if old is None:
                st["read"] = [mark_changed] * len(new_lines)
                st["fresh"] = [False] * len(new_lines)
            else:
                old_lines = split_lines(old)
                st["read"] = carry_read(old_lines, st["read"], new_lines, mark_changed)
                # Lines someone else changed after the user had read the card are "fresh" until the user reads them.
                # The user's own edits (mark_changed) are never fresh.
                st["fresh"] = carry_read(old_lines, st["fresh"], new_lines,
                                         st["ever_read"] and not mark_changed)
            n = st["version"] + 1
            vdir = self.card_path(cid) / "versions"
            vdir.mkdir(exist_ok=True)
            (vdir / f"{n}.md").write_text(text, encoding="utf-8", newline="\n")
            st["version"] = n
            st["hash"] = h
            if not st["baseline"]:
                st["baseline"] = n
        self.save(st)
        return st

    def current_lines(self, st):
        return split_lines(self.version_text(st["id"], st["version"]) or "")

    # ---- listing
    def run_cmd(self, cmd, card=None, state=None):
        subs = {"card": card or "", "state": state or "", "project": str(self.project),
                "flowcards": str(HERE), "python": sys.executable}
        if isinstance(cmd, str):
            args = cmd.format(**subs)
            shell = True
        else:
            args = [a.format(**subs) for a in cmd]
            shell = False
        env = dict(os.environ, FLOWCARDS_PROJECT=str(self.project), FLOWCARDS_CARD=card or "",
                   FLOWCARDS_STATE=state or "")
        # CREATE_NO_WINDOW: under pythonw (the FlowCards window) each script would otherwise flash a console.
        return subprocess.run(args, cwd=self.project, capture_output=True, text=True, shell=shell, env=env,
                              stdin=subprocess.DEVNULL, timeout=self.cfg["command_timeout"], encoding="utf-8",
                              errors="replace", creationflags=0x08000000 if os.name == "nt" else 0)

    def list_cards(self):
        r = self.run_cmd(self.cfg["list_command"])
        if r.returncode != 0:
            raise FlowCardsError("List script failed: " + (r.stderr or r.stdout).strip())
        try:
            data = json.loads(r.stdout)
        except ValueError as e:
            raise FlowCardsError(f"List script did not print JSON: {e}")
        out = {}
        for s in data.get("states", []):
            out[s["name"]] = [self.rel(p) for p in s.get("cards", [])]
        return out

    def sync(self):
        """Run the list script and give every listed card an id. Returns {state: [card ids]}."""
        with self.lock:
            listing = self.list_cards()
            listed = {p for paths in listing.values() for p in paths}
            unknown = [p for p in sorted(listed) if p not in self.index["paths"]]
            if unknown:
                gone = [cid for path, cid in self.index["paths"].items()
                        if path not in listed and not self.abs(path).exists()]
                self.match_renames(unknown, gone)
            self.card_state = {}
            result = {}
            for state, paths in listing.items():
                ids = []
                for p in paths:
                    cid = self.index["paths"].get(p)
                    if cid is None:
                        cid = self.new_card(p)["id"]
                    self.card_state[p] = state
                    self.refresh(cid)
                    ids.append(cid)
                result[state] = ids
            self.save_index()
            return result

    def match_renames(self, unknown, gone):
        """A card moved by someone else keeps its id when its text is close to a card whose file vanished."""
        if not gone:
            return
        old_text = {}
        for cid in gone:
            try:
                st = self.load(cid)
            except FlowCardsError:
                continue
            old_text[cid] = (st, self.version_text(cid, st["version"]) or "")
        for p in unknown:
            try:
                text = self.abs(p).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
            except OSError:
                continue
            best, best_r = None, 0.0
            for cid, (st, old) in old_text.items():
                r = difflib.SequenceMatcher(None, split_lines(old), split_lines(text), autojunk=False).ratio()
                if r > best_r:
                    best, best_r = cid, r
            if best and best_r >= self.cfg["similarity_threshold"]:
                st = old_text.pop(best)[0]
                self.set_path(st, p)

    # ---- feedback
    def fb_path(self, cid):
        return self.fb_dir / f"{cid}.json"

    def feedback(self, cid, create=True):
        fb = read_json(self.fb_path(cid), None)
        if fb is None and create:
            st = self.load(cid)
            fb = {"id": cid, "path": st["path"], "note": "", "annotations": [], "answers": [], "edits": [],
                  "sends": [], "posts": [], "created": now_iso()}
        if fb is not None:
            fb.setdefault("posts", [])   # ids of the user's thread posts not yet applied
        return fb

    def save_feedback(self, fb):
        empty = not (fb["note"].strip() or fb["annotations"] or any(a["answer"].strip() for a in fb["answers"])
                     or fb["edits"] or fb["sends"] or fb.get("posts"))
        if empty:
            if self.fb_path(fb["id"]).exists():
                self.fb_path(fb["id"]).unlink()
        else:
            fb["updated"] = now_iso()
            write_json(self.fb_path(fb["id"]), fb)
        self.write_pending()

    def has_feedback(self, cid):
        return self.fb_path(cid).exists()

    # ---- threads
    # A card's thread is .flowcards/threads/<id>.jsonl, one post per line, oldest first:
    #   {"id": ..., "by": "user" | "agent", "name": "Claude", "time": ..., "text": ...}
    # Posts are only ever appended, so the server and an agent's `reply` command can both add posts safely.
    # Threads stay when feedback is applied: they are the card's conversation.

    def thread_path(self, cid):
        return self.threads_dir / f"{cid}.jsonl"

    def thread(self, cid):
        try:
            with open(self.thread_path(cid), "r", encoding="utf-8") as f:
                raw = f.read()
        except FileNotFoundError:
            return []
        posts = []
        for line in raw.splitlines():
            if line.strip():
                try:
                    posts.append(json.loads(line))
                except ValueError:
                    pass          # a half-written last line; it is complete on the next read
        return posts

    def add_post(self, cid, by, text, name=None):
        text = text.replace("\r\n", "\n").strip("\n")
        if not text.strip():
            raise FlowCardsError("The post is empty.")
        if by not in ("user", "agent"):
            raise FlowCardsError(f"Unknown author {by}")
        post = {"id": secrets.token_hex(4), "by": by, "name": name or ("You" if by == "user" else "Claude"),
                "time": now_iso(), "text": text}
        line = json.dumps(post, ensure_ascii=False) + "\n"
        with open(self.thread_path(cid), "a", encoding="utf-8", newline="\n") as f:
            f.write(line)
        return post

    def user_post(self, cid, text):
        """The user posts in a card's thread. The post also goes to pending feedback, so the agent sees it."""
        with self.lock:
            st = self.load(cid)
            post = self.add_post(cid, "user", text)
            st["thread_seen"] = len(self.thread(cid))
            self.save(st)
            fb = self.feedback(cid)
            fb["posts"].append(post["id"])
            self.save_feedback(fb)
            return self.card_view(cid)

    def resolve(self, key):
        """A card id, or a card path (current or past) relative to the project, to a card id. Never writes."""
        key = str(key).strip()
        if re.fullmatch(r"[0-9a-f]{8}", key) and (self.card_path(key) / "state.json").exists():
            return key
        rel = self.rel(key)
        cid = self.index["paths"].get(rel)
        if cid:
            return cid
        for p in self.cards_dir.glob("*/state.json"):     # a card the project moved since FlowCards last listed it
            st = read_json(p, None)
            if st and rel in st.get("paths", []):
                return st["id"]
        raise FlowCardsError(f"FlowCards does not know the card {key}. Use its id or path from pending.md.")

    def thread_text(self, cid, new_ids=()):
        posts = self.thread(cid)
        out = []
        for p in posts:
            mark = " (new)" if p["id"] in new_ids else ""
            body = p["text"].split("\n")
            out.append(f"- {p['time']} {p['name']}{mark}: {body[0]}")
            out += ["  " + t for t in body[1:]]
        return out

    # ---- card view
    def card_view(self, cid, seen=False):
        """seen: the user has the card open, so every thread post is now seen."""
        with self.lock:
            if seen:
                st = self.load(cid)
                n = len(self.thread(cid))
                if st["thread_seen"] != n:
                    seen_before = st["thread_seen"]
                    st["thread_seen"] = n
                    self.save(st)
                    view = self.card_view(cid)
                    view["thread_new_from"] = seen_before
                    return view
            st = self.refresh(cid)
            lines = self.current_lines(st)
            fb = self.feedback(cid)
            qs = parse_questions(lines, self.cfg["question_label"])
            answers = {a["question"]: a["answer"] for a in fb["answers"]}
            for q in qs:
                q["answer"] = answers.get(q["text"], "")
            current = {q["text"] for q in qs}
            orphan = [a for a in fb["answers"] if a["question"] not in current and a["answer"].strip()]
            unread = sum(1 for t, r in zip(lines, st["read"]) if t.strip() and not r)
            return {
                "id": cid, "path": st["path"], "state": self.card_state.get(st["path"]),
                "subject": subject_of(lines, Path(st["path"]).stem),
                "hash": st["hash"], "version": st["version"], "baseline": st["baseline"],
                "lines": [{"text": t, "read": bool(r)} for t, r in zip(lines, st["read"])],
                "unread": unread, "questions": qs, "orphan_answers": orphan,
                "note": fb["note"], "annotations": fb["annotations"], "edits": len(fb["edits"]),
                "has_delta": st["baseline"] != st["version"],
                "thread": self.thread(cid), "thread_new_from": st["thread_seen"],
                "changed_unseen": self.changed_unseen(st, lines),
            }

    @staticmethod
    def changed_unseen(st, lines):
        """Lines changed by someone else after the user read the card, that the user has not read since."""
        return sum(1 for t, r, f in zip(lines, st["read"], st["fresh"]) if t.strip() and f and not r)

    def card_row(self, cid):
        st = self.load(cid)
        lines = self.current_lines(st)
        qs = parse_questions(lines, self.cfg["question_label"])
        fb = read_json(self.fb_path(cid), None)
        answered = set()
        if fb:
            answered = {a["question"] for a in fb["answers"] if a["answer"].strip()}
        posts = self.thread(cid)
        new_replies = sum(1 for p in posts[st["thread_seen"]:] if p["by"] == "agent")
        changed = self.changed_unseen(st, lines)
        return {
            "id": cid, "path": st["path"], "subject": subject_of(lines, Path(st["path"]).stem),
            "priority": priority_of(lines),
            "unread": sum(1 for t, r in zip(lines, st["read"]) if t.strip() and not r),
            "questions": len(qs), "open_questions": sum(1 for q in qs if q["text"] not in answered),
            "feedback": fb is not None, "hash": st["hash"],
            "posts": len(posts), "new_replies": new_replies, "changed_unseen": changed,
            "unread_response": bool(new_replies or changed),
        }

    def board(self):
        with self.lock:
            listing = self.sync()
            order = [str(p).lower() for p in self.cfg["priorities"] or []]
            states = []
            for s in self.cfg["states"]:
                rows = [self.card_row(cid) for cid in listing.get(s["name"], [])]
                rows.sort(key=lambda r: priority_rank(r["priority"], order))   # stable: list order within a priority
                states.append({"name": s["name"], "label": s["label"], "hidden": s["hidden"], "cards": rows})
            return {"title": self.cfg["title"] or self.project.name, "states": states,
                    "reject_state": self.cfg["reject_state"], "undo_seconds": self.cfg["undo_seconds"],
                    "send_buttons_below": self.cfg["send_buttons_below"], "poll_seconds": self.cfg["poll_seconds"]}

    def delta(self, cid):
        with self.lock:
            st = self.refresh(cid)
            old = self.version_text(cid, st["baseline"]) or ""
            return {"id": cid, "baseline": st["baseline"], "version": st["version"],
                    "rows": line_delta(split_lines(old), self.current_lines(st))}

    # ---- actions
    def mark_read(self, cid, lines=None, read=True):
        with self.lock:
            st = self.refresh(cid)
            if lines is None:
                st["read"] = [True] * len(st["read"])
                st["fresh"] = [False] * len(st["read"])
                st["baseline"] = st["version"]          # "Mark read" resets the delta
                st["ever_read"] = True
            else:
                for i in lines:
                    if 0 <= i < len(st["read"]):
                        st["read"][i] = bool(read)
                        if read:
                            st["fresh"][i] = False
                            st["ever_read"] = True
            self.save(st)
            return self.card_view(cid)

    def annotate(self, cid, start, end, text, ann_id=None):
        with self.lock:
            fb = self.feedback(cid)
            if ann_id:
                for a in fb["annotations"]:
                    if a["id"] == ann_id:
                        if text.strip():
                            a["text"] = text
                            a["updated"] = now_iso()
                        else:
                            fb["annotations"].remove(a)
                        break
            elif text.strip():
                st = self.refresh(cid)
                lines = self.current_lines(st)
                start, end = max(0, int(start)), min(len(lines) - 1, int(end))
                fb["annotations"].append({"id": secrets.token_hex(3), "start": start, "end": end,
                                          "quote": "\n".join(lines[start:end + 1]), "text": text,
                                          "version": st["version"], "created": now_iso()})
            self.save_feedback(fb)
            return self.card_view(cid)

    def set_note(self, cid, text):
        with self.lock:
            fb = self.feedback(cid)
            fb["note"] = text
            self.save_feedback(fb)
            return {"ok": True}

    def answer(self, cid, question, text):
        with self.lock:
            fb = self.feedback(cid)
            for a in fb["answers"]:
                if a["question"] == question:
                    a["answer"] = text
                    a["updated"] = now_iso()
                    break
            else:
                fb["answers"].append({"question": question, "answer": text, "updated": now_iso()})
            fb["answers"] = [a for a in fb["answers"] if a["answer"].strip()]
            self.save_feedback(fb)
            return {"ok": True}

    def edit(self, cid, base_hash, text):
        with self.lock:
            st = self.refresh(cid, force=True)
            if st["hash"] != base_hash:
                raise ConflictError("The card changed on disk since you opened it. Your text was not saved.")
            path = self.abs(st["path"])
            raw = path.read_bytes()
            crlf = b"\r\n" in raw
            old = self.version_text(cid, st["version"]) or ""
            new = text.replace("\r\n", "\n")
            st["ever_read"] = True     # the user worked on this card
            self.save(st)
            with open(path, "w", encoding="utf-8", newline="\r\n" if crlf else "\n") as f:
                f.write(new)
            self.refresh(cid, mark_changed=True, force=True)
            diff = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), "before", "after"))
            fb = self.feedback(cid)
            fb["edits"].append({"time": now_iso(), "diff": diff})
            self.save_feedback(fb)
            return self.card_view(cid)

    def move(self, cid, to_state):
        """Move one card through the project's move script. Returns (ok, new rel path or error)."""
        st = self.load(cid)
        r = self.run_cmd(self.cfg["move_command"], card=st["path"], state=to_state)
        out_lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
        ok = r.returncode == 0
        if ok:
            new = st["path"]
            if out_lines:
                try:
                    new = self.rel(out_lines[-1])
                except FlowCardsError as e:
                    ok, msg = False, str(e)
            if ok:
                self.set_path(st, new)
                self.card_state[new] = to_state
                msg = new
        else:
            msg = (r.stderr or r.stdout or "").strip() or f"move script exit code {r.returncode}"
        with open(self.root / "moves.log", "a", encoding="utf-8") as f:
            f.write(json.dumps({"time": now_iso(), "id": cid, "from": st["path"], "to": to_state,
                                "ok": ok, "result": msg}) + "\n")
        return ok, msg

    def send(self, ids, to_state):
        if to_state not in self.states:
            raise FlowCardsError(f"Unknown state {to_state}")
        with self.lock:
            results = []
            for cid in ids:
                st = self.load(cid)
                from_state = self.card_state.get(st["path"])
                if from_state == to_state:
                    results.append({"id": cid, "ok": False, "error": f"Already in {to_state}"})
                    continue
                before = st["path"]
                ok, msg = self.move(cid, to_state)
                fb = self.feedback(cid)
                fb["sends"].append({"time": now_iso(), "from": from_state, "to": to_state, "path_before": before,
                                    "path_after": msg if ok else before, "ok": ok,
                                    "error": None if ok else msg, "undone": False})
                self.save_feedback(fb)
                results.append({"id": cid, "ok": ok, "from": from_state, "path": msg if ok else before,
                                "error": None if ok else msg})
            mid = secrets.token_hex(4)
            moved = [r for r in results if r["ok"]]
            if moved:
                self.undo[mid] = {"expires": time.time() + self.cfg["undo_seconds"], "to": to_state, "cards": moved}
            return {"move_id": mid if moved else None, "results": results, "undo_seconds": self.cfg["undo_seconds"]}

    def undo_send(self, mid):
        with self.lock:
            batch = self.undo.pop(mid, None)
            if batch is None or time.time() > batch["expires"] + 2:   # 2 s grace for a click on the last second
                raise FlowCardsError("That undo has expired.")
            results = []
            for c in batch["cards"]:
                if not c["from"]:
                    results.append({"id": c["id"], "ok": False, "error": "Its old state is unknown"})
                    continue
                ok, msg = self.move(c["id"], c["from"])
                fb = self.feedback(c["id"])
                for s in reversed(fb["sends"]):
                    if s["to"] == batch["to"] and s["ok"] and not s["undone"]:
                        s["undone"] = True
                        break
                self.save_feedback(fb)
                results.append({"id": c["id"], "ok": ok, "error": None if ok else msg})
            return {"results": results}

    # ---- the one file Claude reads
    def all_feedback(self):
        out = []
        for p in sorted(self.fb_dir.glob("*.json")):
            fb = read_json(p, None)
            if fb:
                out.append(fb)
        return out

    def write_pending(self):
        fbs = self.all_feedback()
        parts = ["# FlowCards feedback", "",
                 f"Written {now_iso()} from `.flowcards/feedback/`. {len(fbs)} card(s) with feedback not yet applied.",
                 "Line numbers start at 1. Quotes are the card text the comment was made on.",
                 "After applying a card's feedback: `python <FlowCards>/flowcards.py applied --project <project> <card id>`"
                 " (or `--all`).",
                 "To answer the user on a card's thread (they see it in FlowCards): "
                 "`python <FlowCards>/flowcards.py reply --project <project> <card id> \"your reply\"`"
                 " (or `--file <reply.md>`).", ""]
        for fb in fbs:
            cid = fb["id"]
            try:
                st = self.load(cid)
                lines = self.current_lines(st)
                subject = subject_of(lines, Path(st["path"]).stem)
            except FlowCardsError:
                lines, subject = [], fb["path"]
            state = self.card_state.get(fb["path"])
            parts += [f"## {subject}", "", f"Card: `{fb['path']}` (id {cid}" + (f", state {state})" if state else ")"), ""]
            if fb["sends"]:
                parts.append("Sends:")
                for s in fb["sends"]:
                    res = "undone" if s["undone"] else ("moved" if s["ok"] else "refused: " + (s["error"] or ""))
                    parts.append(f"- {s['time']}: {s['from']} -> {s['to']} ({res})")
                parts.append("")
            if fb["note"].strip():
                parts += ["Comment on the whole card:", "", fb["note"].strip(), ""]
            if fb.get("posts"):
                parts += ["Thread (oldest first; the user's posts marked (new) are not applied yet):", ""]
                parts += self.thread_text(cid, set(fb["posts"]))
                parts.append("")
            if fb["annotations"]:
                parts.append("Annotations:")
                parts.append("")
                for a in sorted(fb["annotations"], key=lambda a: a["start"]):
                    rng = f"Line {a['start'] + 1}" if a["start"] == a["end"] else f"Lines {a['start'] + 1}-{a['end'] + 1}"
                    parts.append(f"- {rng}:")
                    parts += ["  > " + q for q in a["quote"].split("\n")]
                    parts += ["  " + t for t in a["text"].strip().split("\n")]
                parts.append("")
            answers = [a for a in fb["answers"] if a["answer"].strip()]
            if answers:
                parts.append("Answers:")
                parts.append("")
                for a in answers:
                    parts.append(f"- Q: {a['question']}")
                    parts += ["  A: " + a["answer"].strip().split("\n")[0]]
                    parts += ["     " + t for t in a["answer"].strip().split("\n")[1:]]
                parts.append("")
            if fb["edits"]:
                parts += ["Edited in FlowCards (already saved to the card file):", "", "```diff"]
                for e in fb["edits"]:
                    parts.append(e["diff"].rstrip("\n"))
                parts += ["```", ""]
        text = "\n".join(parts).rstrip("\n") + "\n"
        (self.root / "pending.md").write_text(text, encoding="utf-8", newline="\n")
        write_json(self.root / "pending.json", {"written": now_iso(), "cards": fbs})
        return text

    def applied(self, keys, all_cards=False):
        done = []
        with self.lock:
            targets = []
            if all_cards:
                targets = [fb["id"] for fb in self.all_feedback()]
            else:
                for k in keys:
                    cid = k if self.fb_path(k).exists() else self.index["paths"].get(self.rel(k))
                    if not cid or not self.fb_path(cid).exists():
                        raise FlowCardsError(f"No pending feedback for {k}")
                    targets.append(cid)
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            for cid in targets:
                shutil.move(str(self.fb_path(cid)), str(self.applied_dir / f"{cid}-{stamp}.json"))
                done.append(cid)
            self.write_pending()
        return done


class ConflictError(FlowCardsError):
    pass


# ---------------------------------------------------------------- HTTP

class Handler(http.server.BaseHTTPRequestHandler):
    store = None
    pages = None      # appwindow.Pages when FlowCards runs in its own window: which pages are open
    server_version = "FlowCards/" + VERSION

    def log_message(self, fmt, *args):
        pass

    def parse_request(self):
        ok = super().parse_request()
        if ok and self.pages:
            self.pages.touch()
        return ok

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path == "/api/ping":
                return self._send(200, {"flowcards": True, "version": VERSION})
            if u.path == "/api/board":
                return self._send(200, self.store.board())
            if u.path == "/api/card":
                return self._send(200, self.store.card_view(q["id"][0], seen=q.get("seen") == ["1"]))
            if u.path == "/api/delta":
                return self._send(200, self.store.delta(q["id"][0]))
            if u.path == "/api/pending":
                with self.store.lock:
                    return self._send(200, self.store.write_pending().encode("utf-8"), "text/markdown; charset=utf-8")
        except FlowCardsError as e:
            return self._send(400, {"error": str(e)})
        name = "index.html" if u.path in ("/", "") else u.path.lstrip("/")
        f = (STATIC / name).resolve()
        if STATIC.resolve() not in f.parents or not f.is_file():
            return self._send(404, {"error": "not found"})
        ctype = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}.get(f.suffix, "text/plain")
        return self._send(200, f.read_bytes(), ctype + "; charset=utf-8")

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
            return self._send(403, {"error": "bad origin"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(n) or b"{}")
            s = self.store
            p = urllib.parse.urlparse(self.path).path
            if p == "/api/page":     # a page opened or closed; the window server stops when none is open
                if self.pages:
                    (self.pages.hello if data.get("open") else self.pages.bye)(str(data["page"]))
                return self._send(200, {"ok": True})
            if p == "/api/read":
                return self._send(200, s.mark_read(data["id"], data.get("lines"), data.get("read", True)))
            if p == "/api/annotate":
                return self._send(200, s.annotate(data["id"], data.get("start", 0), data.get("end", 0),
                                                  data.get("text", ""), data.get("ann_id")))
            if p == "/api/note":
                return self._send(200, s.set_note(data["id"], data.get("text", "")))
            if p == "/api/post":
                return self._send(200, s.user_post(data["id"], data.get("text", "")))
            if p == "/api/answer":
                return self._send(200, s.answer(data["id"], data["question"], data.get("text", "")))
            if p == "/api/edit":
                return self._send(200, s.edit(data["id"], data["base_hash"], data["text"]))
            if p == "/api/send":
                return self._send(200, s.send(data["ids"], data["to"]))
            if p == "/api/undo":
                return self._send(200, s.undo_send(data["move_id"]))
            return self._send(404, {"error": "not found"})
        except ConflictError as e:
            return self._send(409, {"error": str(e)})
        except (FlowCardsError, KeyError, ValueError) as e:
            return self._send(400, {"error": str(e)})


def make_server(store, port):
    handler = type("BoundHandler", (Handler,), {"store": store})
    return Server(("127.0.0.1", port), handler)


class Server(http.server.ThreadingHTTPServer):
    # HTTPServer reuses addresses, and on Windows that lets a second FlowCards bind a port the first one still
    # answers on. Without it, a taken port fails to bind and main() moves to the next one.
    allow_reuse_address = False
    allow_reuse_port = False


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(prog="flowcards", description="Batch review of markdown cards on a kanban board.")
    ap.add_argument("command", nargs="?", default="serve",
                    choices=["serve", "window", "check", "pending", "applied", "thread", "reply"],
                    help="serve: a server you open in a browser. window: FlowCards in its own window; the server "
                         "stops when the window closes (see appwindow.py)")
    ap.add_argument("cards", nargs="*",
                    help="applied: card ids or paths. thread: one card. reply: one card, then the reply text "
                         "(\"-\" reads it from stdin)")
    ap.add_argument("--file", help="reply: read the reply text from this file (UTF-8)")
    ap.add_argument("--name", default="Claude", help="reply: the name shown on the post (default: Claude)")
    ap.add_argument("--project", default=".", help="project folder (default: current folder)")
    ap.add_argument("--config", help="config file (default: <project>/.flowcards/config.json)")
    ap.add_argument("--port", type=int)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--all", action="store_true", help="applied: every card with pending feedback")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.project, a.config)
        store = Store(a.project, cfg)
        if a.command == "window":
            import appwindow
            return appwindow.run(store, make_server)
        if a.command == "check":
            listing = store.sync()
            for s in cfg["states"]:
                print(f"{s['name']}: {len(listing.get(s['name'], []))} card(s)")
            extra = set(listing) - set(store.states)
            if extra:
                print("List script printed states not in config.json: " + ", ".join(sorted(extra)))
            print("OK")
            return 0
        if a.command == "pending":
            try:
                store.sync()
            except FlowCardsError:
                pass
            sys.stdout.write(store.write_pending())
            return 0
        if a.command == "applied":
            if not a.cards and not a.all:
                ap.error("applied needs card ids/paths or --all")
            done = store.applied(a.cards, a.all)
            print(f"Moved feedback to .flowcards/feedback/applied/: {', '.join(done) or 'none'}")
            return 0
        if a.command in ("thread", "reply"):
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            if not a.cards:
                ap.error(f"{a.command} needs a card id or path")
            cid = store.resolve(a.cards[0])
            st = store.load(cid)
            if a.command == "reply":
                if a.file:
                    text = Path(a.file).read_text(encoding="utf-8")
                elif a.cards[1:] == ["-"]:
                    text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
                else:
                    text = " ".join(a.cards[1:])
                if not text.strip():
                    ap.error("reply needs the reply text, \"-\" for stdin, or --file")
                store.add_post(cid, "agent", text, a.name)
                print(f"Posted to the thread of {st['path']} (id {cid}).")
                return 0
            lines = store.thread_text(cid)
            subject = subject_of(store.current_lines(st), Path(st["path"]).stem)
            sys.stdout.write("\n".join([f"# {subject}", "", f"Card: `{st['path']}` (id {cid})", ""]
                                       + (lines or ["No posts yet."])) + "\n")
            return 0
        port = a.port or cfg["port"]
        for tries in range(20):  # The port may be taken by another program: use the next free one.
            try:
                srv = make_server(store, port)
                break
            except OSError:
                if a.port or tries == 19:
                    raise FlowCardsError(f"port {port} is in use; pick another with --port or \"port\" in config.json")
                port += 1
        url = f"http://127.0.0.1:{port}/"
        print(f"FlowCards {VERSION} for {store.project}")
        print(f"Open {url}  (Ctrl+C to stop)", flush=True)
        if not a.no_browser:
            webbrowser.open(url)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    except Exception as e:
        if a.command != "window":
            if isinstance(e, FlowCardsError):
                print(f"flowcards: {e}", file=sys.stderr)
                return 2
            raise
        import appwindow       # no console in window mode: say what went wrong where the user can see it
        appwindow.message_box(f"FlowCards could not start for {a.project}:\n\n{e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
