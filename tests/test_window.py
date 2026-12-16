#!/usr/bin/env python3
"""Windows check of `flowcards.py window` on a copy of examples/demo-project. It opens real windows, so run it where
nobody is working (Doomerfall runs it through quiet_run.py on a private desktop):

  python tests/test_window.py

Checks: starting it opens one FlowCards window and no console window; a second start while one is open opens a second
window on the same server and exits; closing every window stops the server (its port stops answering and the process
ends); starting again after that works; a taken config port does not matter.
"""
import ctypes
import ctypes.wintypes as wt
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
PYTHONW = str(Path(sys.executable).with_name("pythonw.exe"))
user32 = ctypes.WinDLL("user32", use_last_error=True)
FAILS = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"\n     {detail}"), flush=True)
    if not ok:
        FAILS.append(name)


def windows():
    """Visible top-level windows on this desktop: [(hwnd, class, title)]."""
    out = []
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(512)
            cls = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, 512)
            user32.GetClassNameW(hwnd, cls, 256)
            out.append((hwnd, cls.value, title.value))
        return True
    user32.EnumWindows(proc(each), 0)
    return out


def board_windows():
    return [w for w in windows() if w[2].endswith("FlowCards")]


def consoles():
    return {w[0] for w in windows() if w[1] in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS")}


class ConsoleWatch:
    """Records any console window that appears while FlowCards runs."""

    def __init__(self):
        self.before = consoles()
        self.seen = set()
        self.stop = False
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while not self.stop:
            self.seen |= consoles() - self.before
            time.sleep(0.1)


def wait(cond, seconds):
    end = time.time() + seconds
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.2)
    return cond()


def alive(url):
    try:
        with urllib.request.urlopen(url + "api/ping", timeout=2) as r:
            return json.loads(r.read()).get("flowcards") is True
    except OSError:
        return False


def start(project):
    return subprocess.Popen([PYTHONW, str(HERE / "flowcards.py"), "window", "--project", str(project)])


def close_all():
    for hwnd, _, _ in board_windows():
        user32.PostMessageW(hwnd, 0x0010, 0, 0)   # WM_CLOSE, as the window's close button sends


def main():
    temp = Path(tempfile.mkdtemp(prefix="flowcards-window-"))
    procs = []
    try:
        project = temp / "project"
        shutil.copytree(HERE / "examples" / "demo-project", project)
        import os
        os.environ["FLOWCARDS_PROFILES"] = str(temp / "profiles")
        cfg = json.loads((project / ".flowcards" / "config.json").read_text(encoding="utf-8"))
        taken = socket.socket()     # the config's port is taken (by us, or already by something else)
        try:
            taken.bind(("127.0.0.1", cfg.get("port", 8765)))
            taken.listen()
        except OSError:
            print(f"port {cfg.get('port', 8765)} is already taken by another program")
        check("no FlowCards window before the test", not board_windows(), board_windows())
        watch = ConsoleWatch()

        first = start(project)
        procs.append(first)
        info_path = project / ".flowcards" / "window.json"
        info = wait(lambda: info_path.exists() and json.loads(info_path.read_text(encoding="utf-8")), 20)
        url = info and info["url"]
        check("first start: server up", url and alive(url), info)
        check("first start: one board window", wait(lambda: len(board_windows()) == 1, 30), board_windows())
        check("first start: the board loaded (title is '<project> · FlowCards')",
              wait(lambda: any(" · FlowCards" in w[2] for w in board_windows()), 30), board_windows())

        second = start(project)
        procs.append(second)
        code = wait(lambda: second.poll() is not None, 20) and second.returncode
        check("second start while open: exits after handing over", second.poll() == 0, code)
        check("second start: a second window on the same server",
              wait(lambda: len(board_windows()) == 2, 30) and alive(url), board_windows())
        check("second start: the first is still the one serving", first.poll() is None)

        close_all()
        check("closing the windows: the FlowCards process ends", wait(lambda: first.poll() is not None, 20))
        check("closing the windows: the port no longer answers", not alive(url))
        check("closing the windows: no board window left", wait(lambda: not board_windows(), 10), board_windows())
        check("closing the windows: window.json removed", not info_path.exists())

        third = start(project)
        procs.append(third)
        info = wait(lambda: info_path.exists() and json.loads(info_path.read_text(encoding="utf-8")), 20)
        check("start after closing: server up", info and alive(info["url"]), info)
        check("start after closing: one board window", wait(lambda: len(board_windows()) == 1, 30), board_windows())
        close_all()
        check("start after closing: closing stops it", wait(lambda: third.poll() is not None, 20)
              and not alive(info["url"]))

        watch.stop = True
        check("no console window appeared", not watch.seen, watch.seen)
        log = project / ".flowcards" / "window.log"
        print(log.read_text(encoding="utf-8") if log.exists() else "(no window.log)")
        taken.close()
    finally:
        for p in procs:
            if p.poll() is None:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        close_all()
        time.sleep(1)
        shutil.rmtree(temp, ignore_errors=True)
    print(f"{len(FAILS)} failed" if FAILS else "all passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
