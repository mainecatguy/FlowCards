"""FlowCards in a window of its own: `python flowcards.py window --project <project>`.

The board opens as an app window (Microsoft Edge or Chrome in --app mode: no address bar, no tabs) on a private
browser profile. The server picks a free port itself, so a taken port never stops it, and it lives only while its
window is open:

- Each page says hello when it loads and goodbye when it closes. When no page has been open for a few seconds,
  the server stops and closes the browser it started.
- If the browser it started exits (closed, crashed), the server stops too.
- Starting FlowCards again for a project that already has one open opens another window on that server.

Run it with pythonw.exe (or a shortcut to it) and no console window opens either. Startup errors go to a message
box and to .flowcards/window.log.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

GRACE_SECONDS = 4          # a page reloading says goodbye and hello again within this
FIRST_PAGE_SECONDS = 60    # the window must load the board within this, or FlowCards gives up
QUIET_SECONDS = 120        # after the browser process exits, stop once no page has asked anything for this long
NO_WINDOW = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW


class WindowError(Exception):
    pass


class Pages:
    """The pages open on this server: hello adds one, bye removes it, any request counts as activity."""

    def __init__(self):
        self.lock = threading.Lock()
        self.open = set()
        self.ever = False
        self.empty_since = time.monotonic()
        self.last_request = time.monotonic()

    def hello(self, page):
        with self.lock:
            self.open.add(page)
            self.ever = True

    def bye(self, page):
        with self.lock:
            self.open.discard(page)
            if not self.open:
                self.empty_since = time.monotonic()

    def touch(self):
        self.last_request = time.monotonic()

    def all_closed(self):
        with self.lock:
            return self.ever and not self.open and time.monotonic() - self.empty_since > GRACE_SECONDS


# ---------------------------------------------------------------- locks

class FileLock:
    """An exclusive lock on a file, held until release() or the process ends (the OS drops it then)."""

    def __init__(self, path):
        self.path = Path(path)
        self.f = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self.f = f
        return True

    def release(self):
        if self.f:
            try:
                if os.name == "nt":
                    import msvcrt
                    self.f.seek(0)
                    msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self.f.close()
            self.f = None


def take_profile():
    """A browser profile folder no other FlowCards is using. Profiles are kept, so the window keeps its size."""
    base = Path(os.environ.get("FLOWCARDS_PROFILES") or
                Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "FlowCards" / "window")
    for n in range(50):
        d = base / f"profile-{n}"
        lock = FileLock(d / "flowcards.lock")
        if lock.acquire():
            return d, lock
    raise WindowError(f"Every FlowCards browser profile in {base} is in use.")


# ---------------------------------------------------------------- browser

def find_browser():
    env = os.environ.get("FLOWCARDS_BROWSER")
    if env:
        return env
    if os.name == "nt":
        roots = [os.environ.get(k) for k in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")]
        rels = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
                r"Chromium\Application\chrome.exe"]
        for rel in rels:
            for root in roots:
                if root and Path(root, rel).is_file():
                    return str(Path(root, rel))
    for name in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chromium-browser", "chrome"):
        p = shutil.which(name)
        if p:
            return p
    raise WindowError("FlowCards needs Microsoft Edge or Google Chrome for its window, and found neither. "
                      "Set FLOWCARDS_BROWSER to one, or run `flowcards.py serve` and open the address it prints.")


def open_window(browser, url, profile):
    args = [browser, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--disable-background-mode", "--disable-sync", "--hide-crash-restore-bubble", "--window-size=1400,900"]
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)


def kill_tree(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, creationflags=NO_WINDOW)
    else:
        proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()


# ---------------------------------------------------------------- run

class Log:
    def __init__(self, path):
        self.path = Path(path)

    def __call__(self, msg):
        line = f"{datetime.datetime.now().isoformat(timespec='seconds')} [{os.getpid()}] {msg}\n"
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass


def server_alive(url):
    try:
        with urllib.request.urlopen(url + "api/ping", timeout=3) as r:
            return json.loads(r.read()).get("flowcards") is True
    except (OSError, ValueError):
        return False


def join_open(root, browser, log):
    """Another FlowCards for this project is open: open one more window on it. True if that worked."""
    info_path = root / "window.json"
    for _ in range(20):     # the other one may still be starting
        info = None
        try:
            info = json.loads(info_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if info and server_alive(info["url"]):
            log(f"joining the open FlowCards at {info['url']} (pid {info['pid']})")
            # Same profile as the open window: the browser hands the new window to its running process and exits.
            open_window(browser, info["url"], info["profile"])
            return True
        time.sleep(0.5)
    log("another FlowCards holds the project lock but does not answer; starting a separate one")
    return False


def run(store, make_server):
    root = store.root
    log = Log(root / "window.log")
    browser = find_browser()
    project_lock = FileLock(root / "window.lock")
    if not project_lock.acquire():
        if join_open(root, browser, log):
            return 0
        project_lock = None
    profile, profile_lock = take_profile()
    pages = Pages()
    srv = make_server(store, 0)            # port 0: the OS picks a free port, so a taken port never matters
    srv.RequestHandlerClass.pages = pages
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if project_lock:
        (root / "window.json").write_text(json.dumps({"url": url, "pid": os.getpid(), "profile": str(profile)}),
                                          encoding="utf-8")
    log(f"serving {store.project} at {url}; browser {browser}; profile {profile}")
    proc = open_window(browser, url, profile)
    started = time.monotonic()
    reason = None
    try:
        while reason is None:
            time.sleep(0.5)
            if pages.all_closed():
                reason = "every window closed"
            elif not pages.ever and time.monotonic() - started > FIRST_PAGE_SECONDS:
                reason = f"no window loaded the board within {FIRST_PAGE_SECONDS} s"
            elif proc.poll() is not None:
                # The browser exited. If it handed the window to a browser already running on this profile, the
                # page still works; stop once it goes quiet instead.
                if not pages.ever or time.monotonic() - pages.last_request > QUIET_SECONDS:
                    reason = f"browser exited (code {proc.returncode})"
    except KeyboardInterrupt:
        reason = "interrupted"
    log(f"stopping: {reason}")
    srv.shutdown()
    srv.server_close()
    kill_tree(proc)
    if project_lock:
        try:
            (root / "window.json").unlink()
        except OSError:
            pass
        project_lock.release()
    profile_lock.release()
    return 0 if pages.ever else 1


def message_box(text, title="FlowCards"):
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)
            return
        except Exception:
            pass
    print(text, file=sys.stderr)
