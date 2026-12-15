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


class ThreadTests(unittest.TestCase):
    """The card thread, and what makes a card an "unread response"."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.proj = project_copy(self.tmp)
        self.store = fc.Store(self.proj, fc.load_config(self.proj))
        self.store.sync()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def row(self, rel):
        for s in self.store.board()["states"]:
            for c in s["cards"]:
                if c["path"] == rel:
                    return c
        raise AssertionError(rel)

    def cli(self, *args, stdin=None):
        import io
        import contextlib
        out = io.StringIO()
        old_in = sys.stdin
        if stdin is not None:
            sys.stdin = io.TextIOWrapper(io.BytesIO(stdin.encode("utf-8")), encoding="utf-8")
        try:
            with contextlib.redirect_stdout(out):
                code = fc.main(list(args) + ["--project", str(self.proj)])
        finally:
            sys.stdin = old_in
        return code, out.getvalue()

    def test_back_and_forth(self):
        rel = "cards/refinement/night-lights.md"
        cid = self.store.index["paths"][rel]
        view = self.store.user_post(cid, "Why dawn and not sunrise?")
        self.assertEqual([p["by"] for p in view["thread"]], ["user"])
        self.assertIn("Why dawn and not sunrise?", (self.proj / ".flowcards/pending.md").read_text(encoding="utf-8"))
        self.assertFalse(self.row(rel)["unread_response"])        # the user's own post is not a response

        # the agent reads the thread and replies by path, in one command each
        code, out = self.cli("thread", rel)
        self.assertEqual(code, 0)
        self.assertIn("You: Why dawn and not sunrise?", out)
        code, out = self.cli("reply", rel, "Dawn", "is", "earlier.")
        self.assertEqual(code, 0, out)
        code, _ = self.cli("reply", cid, "-", stdin="Second line\nwith ünïcode")
        self.assertEqual(code, 0)
        f = Path(self.tmp) / "r.md"
        f.write_text("From a file.", encoding="utf-8")
        self.assertEqual(self.cli("reply", cid, "--file", str(f))[0], 0)
        r = self.row(rel)
        self.assertEqual((r["posts"], r["new_replies"], r["unread_response"]), (4, 3, True))

        # the user opens the card: the replies show, marked new once, and are then seen
        view = self.store.card_view(cid, seen=True)
        self.assertEqual([p["text"] for p in view["thread"][1:]],
                         ["Dawn is earlier.", "Second line\nwith ünïcode", "From a file."])
        self.assertEqual(view["thread_new_from"], 1)
        self.assertFalse(self.row(rel)["unread_response"])
        self.assertEqual(self.store.card_view(cid, seen=True)["thread_new_from"], 4)

        # a reply to a card the user never read still counts
        rel2 = "cards/refinement/shop-hours.md"
        self.assertFalse(self.row(rel2)["unread_response"])
        self.cli("reply", rel2, "A note.")
        self.assertTrue(self.row(rel2)["unread_response"])

        # applying feedback keeps the thread
        self.store.applied([cid])
        self.assertEqual(len(self.store.thread(cid)), 4)
        self.assertEqual(self.cli("reply", "cards/nope.md", "x")[0], 2)

    def test_reply_to_moved_card(self):
        rel = "cards/refinement/shop-hours.md"
        cid = self.store.index["paths"][rel]
        new = self.proj / "cards/planning/shop-hours.md"
        shutil.move(str(self.proj / rel), str(new))
        self.store.sync()
        self.assertEqual(self.cli("reply", rel, "old path still works")[0], 0)
        self.assertEqual(self.store.thread(cid)[0]["text"], "old path still works")

    def test_changed_after_read(self):
        rel = "cards/refinement/night-lights.md"
        cid = self.store.index["paths"][rel]
        p = self.proj / rel
        # never read: a change does not list it
        p.write_text(p.read_text(encoding="utf-8") + "\nChanged before reading.\n", encoding="utf-8")
        self.assertFalse(self.row(rel)["unread_response"])
        # read, then changed: listed, with only the changed line counted
        self.store.mark_read(cid)
        self.assertFalse(self.row(rel)["unread_response"])
        p.write_text(p.read_text(encoding="utf-8").replace("go out at dawn", "go out at sunrise"), encoding="utf-8")
        r = self.row(rel)
        self.assertEqual((r["unread_response"], r["changed_unseen"]), (True, 1))
        # reading that line clears it
        i = next(i for i, l in enumerate(self.store.card_view(cid)["lines"]) if "sunrise" in l["text"])
        self.store.mark_read(cid, [i], True)
        self.assertFalse(self.row(rel)["unread_response"])
        # changed again, and Mark read clears it
        p.write_text(p.read_text(encoding="utf-8") + "\nOne more.\n", encoding="utf-8")
        self.assertTrue(self.row(rel)["unread_response"])
        self.store.mark_read(cid)
        self.assertFalse(self.row(rel)["unread_response"])

    def test_partly_read_card_not_listed_until_changed(self):
        rel = "cards/refinement/shop-hours.md"
        cid = self.store.index["paths"][rel]
        self.store.mark_read(cid, [0], True)
        self.assertFalse(self.row(rel)["unread_response"])   # unread lines, but nothing changed since

    def test_users_own_edit_not_listed(self):
        rel = "cards/refinement/shop-hours.md"
        cid = self.store.index["paths"][rel]
        self.store.mark_read(cid)
        view = self.store.card_view(cid)
        self.store.edit(cid, view["hash"], "\n".join(l["text"] for l in view["lines"]) + "\nMy line\n")
        self.assertFalse(self.row(rel)["unread_response"])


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
        view = self.req("/api/post", {"id": cid, "text": "A thread post."})
        self.assertEqual(view["thread"][-1]["text"], "A thread post.")
        self.req("/api/post", {"id": cid, "text": "  "}, expect=400)
        self.store.add_post(cid, "agent", "An agent reply.")
        _, c = self.find(self.req("/api/board"), "night-lights")
        self.assertEqual(c["new_replies"], 1)
        view = self.req(f"/api/card?seen=1&id={cid}")
        self.assertEqual(view["thread_new_from"], 1)
        _, c = self.find(self.req("/api/board"), "night-lights")
        self.assertEqual(c["new_replies"], 0)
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
