"""Tests for FlowCards. Run:  python -m unittest discover -s tests"""
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import flowcards as fc  # noqa: E402


class TextTests(unittest.TestCase):
    def test_carry_read_keeps_unchanged_lines(self):
        old = ["# T", "", "a", "b", "c"]
        new = ["# T", "", "a", "B changed", "c", "d"]
        out = fc.carry_read(old, [True] * 5, new)
        self.assertEqual(out, [True, True, True, False, True, False])

    def test_carry_read_mark_changed(self):
        out = fc.carry_read(["a", "b"], [False, True], ["a", "x", "b"], mark_changed=True)
        self.assertEqual(out, [False, True, True])

    def test_delta(self):
        rows = fc.line_delta(["a", "b", "c"], ["a", "B", "c"])
        self.assertEqual([r["op"] for r in rows], ["same", "del", "add", "same"])
        self.assertEqual(rows[2]["line"], 1)

    def test_questions(self):
        lines = ["# Card", "", "**Questions:**", "- First one?", "  continues here", "- Second?", "", "Done when:",
                 "- not a question"]
        qs = fc.parse_questions(lines)
        self.assertEqual([q["text"] for q in qs], ["First one? continues here", "Second?"])
        self.assertEqual((qs[0]["line"], qs[0]["end"]), (3, 4))

    def test_questions_numbered_heading_and_inline(self):
        lines = ["## Questions:", "1. One", "2. Two", "", "## Next", "Questions: inline one?"]
        self.assertEqual([q["text"] for q in fc.parse_questions(lines)], ["One", "Two", "inline one?"])

    def test_questions_custom_label(self):
        self.assertEqual([q["text"] for q in fc.parse_questions(["Open:", "- x"], "Open:")], ["x"])

    def test_subject(self):
        self.assertEqual(fc.subject_of(["", "# Hello", "x"], "f"), "Hello")
        self.assertEqual(fc.subject_of(["first line"], "f"), "first line")


def project_copy(tmp):
    proj = Path(tmp) / "proj"
    shutil.copytree(ROOT / "examples" / "demo-project", proj)
    return proj


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.proj = project_copy(self.tmp)
        self.store = fc.Store(self.proj, fc.load_config(self.proj))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cid(self, rel):
        self.store.sync()
        return self.store.index["paths"][rel]

    def test_outside_edit_only_changed_lines_unread(self):
        rel = "cards/refinement/night-lights.md"
        cid = self.cid(rel)
        self.store.mark_read(cid)
        p = self.proj / rel
        text = p.read_text(encoding="utf-8").replace("go out at dawn", "go out at sunrise")
        p.write_text(text + "\nA new last line.\n", encoding="utf-8")
        view = self.store.card_view(cid)
        unread = [i for i, l in enumerate(view["lines"]) if l["text"].strip() and not l["read"]]
        changed = [i for i, l in enumerate(view["lines"]) if "sunrise" in l["text"] or "new last line" in l["text"]]
        self.assertEqual(unread, changed)
        self.assertTrue(view["has_delta"])
        # Mark read resets the delta.
        view = self.store.mark_read(cid)
        self.assertEqual(view["unread"], 0)
        self.assertFalse(view["has_delta"])

    def test_single_line_read(self):
        cid = self.cid("cards/refinement/shop-hours.md")
        view = self.store.mark_read(cid, [0], True)
        self.assertTrue(view["lines"][0]["read"])
        self.assertFalse(view["lines"][2]["read"])
        view = self.store.mark_read(cid, [0], False)
        self.assertFalse(view["lines"][0]["read"])

    def test_outside_rename_keeps_identity(self):
        rel = "cards/refinement/shop-hours.md"
        cid = self.cid(rel)
        self.store.mark_read(cid)
        new = self.proj / "cards/planning/07.shop-hours-renamed.md"
        shutil.move(str(self.proj / rel), str(new))
        self.store.sync()
        self.assertEqual(self.store.index["paths"]["cards/planning/07.shop-hours-renamed.md"], cid)
        self.assertEqual(self.store.card_view(cid)["unread"], 0)

    def test_edit_conflict_and_edit_lines_read(self):
        rel = "cards/refinement/shop-hours.md"
        cid = self.cid(rel)
        view = self.store.card_view(cid)
        (self.proj / rel).write_text("# Changed by an agent\n", encoding="utf-8")
        with self.assertRaises(fc.ConflictError):
            self.store.edit(cid, view["hash"], "mine")
        view = self.store.card_view(cid)
        view = self.store.edit(cid, view["hash"], "# Changed by an agent\nMy new line\n")
        self.assertTrue(view["lines"][1]["read"])
        self.assertIn("My new line", (self.proj / rel).read_text(encoding="utf-8"))


class HttpTests(unittest.TestCase):
    """End to end over HTTP, with the demo project's real list and move scripts."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.proj = project_copy(cls.tmp)
        cls.store = fc.Store(cls.proj, fc.load_config(cls.proj))
        cls.srv = fc.make_server(cls.store, 0)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, path, body=None, expect=200):
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                self.assertEqual(resp.status, expect)
                raw = resp.read()
        except urllib.error.HTTPError as e:
            body = e.read()
            self.assertEqual(e.code, expect, body)
            return json.loads(body or b"{}")
        return raw if path.startswith("/api/pending") else json.loads(raw)

    def find(self, board, name):
        for s in board["states"]:
            for c in s["cards"]:
                if name in c["path"]:
                    return s["name"], c
        return None, None

    def test_page_served(self):
        with urllib.request.urlopen(self.base + "/") as r:
            self.assertIn(b"FlowCards", r.read())

    def test_flow(self):
        board = self.req("/api/board")
        self.assertEqual([s["name"] for s in board["states"]], ["refinement", "planning", "todo", "rejected"])
        state, c = self.find(board, "night-lights")
        self.assertEqual(state, "refinement")
        self.assertEqual(c["open_questions"], 2)

        # read, annotate, answer, note
        cid = c["id"]
        view = self.req("/api/read", {"id": cid})
        self.assertEqual(view["unread"], 0)
        q = view["questions"][0]["text"]
        self.req("/api/answer", {"id": cid, "question": q, "text": "Yes, in fog too."})
        self.req("/api/annotate", {"id": cid, "start": 4, "end": 5, "text": "Say which towns."})
        self.req("/api/note", {"id": cid, "text": "Looks good otherwise."})
        _, c = self.find(self.req("/api/board"), "night-lights")
        self.assertEqual(c["open_questions"], 1)
        self.assertTrue(c["feedback"])

        # send (unanswered questions don't stop it), then undo moves it back
        r = self.req("/api/send", {"ids": [cid], "to": "todo"})
        self.assertTrue(r["results"][0]["ok"], r)
        self.assertTrue((self.proj / "cards/todo/night-lights.md").exists())
        state, _ = self.find(self.req("/api/board"), "night-lights")
        self.assertEqual(state, "todo")
        self.req("/api/undo", {"move_id": r["move_id"]})
        self.assertTrue((self.proj / "cards/refinement/night-lights.md").exists())
        state, c2 = self.find(self.req("/api/board"), "night-lights")
        self.assertEqual((state, c2["id"]), ("refinement", cid))
        self.req("/api/undo", {"move_id": r["move_id"]}, expect=400)   # one undo only

        # a refused move shows the reason and leaves the card where it was
        shutil.copy(self.proj / "cards/refinement/shop-hours.md", self.proj / "cards/planning/shop-hours.md")
        _, sh = self.find(self.req("/api/board"), "refinement/shop-hours")
        r = self.req("/api/send", {"ids": [sh["id"]], "to": "planning"})
        self.assertFalse(r["results"][0]["ok"])
        self.assertIn("already exists", r["results"][0]["error"])
        (self.proj / "cards/planning/shop-hours.md").unlink()

        # reject goes to the hidden rejected state
        r = self.req("/api/send", {"ids": [sh["id"]], "to": "rejected"})
        self.assertTrue(r["results"][0]["ok"])
        self.assertTrue((self.proj / "cards/rejected/shop-hours.md").exists())

        # every card's feedback in one file
        pending = (self.proj / ".flowcards/pending.md").read_text(encoding="utf-8")
        for s in ["Yes, in fog too.", "Say which towns.", "Looks good otherwise.", "refinement -> todo (undone)",
                  "refinement -> rejected (moved)", "Lines 5-6:"]:
            self.assertIn(s, pending)
        data = json.loads((self.proj / ".flowcards/pending.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(data["cards"]), 2)

        # applied clears it
        done = self.store.applied([cid])
        self.assertEqual(done, [cid])
        self.assertNotIn("Say which towns.", (self.proj / ".flowcards/pending.md").read_text(encoding="utf-8"))

    def test_bad_origin_refused(self):
        r = urllib.request.Request(self.base + "/api/note", data=b"{}", headers={"Origin": "http://evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(r)
        self.assertEqual(e.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
