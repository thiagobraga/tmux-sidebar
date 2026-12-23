"""Test infra: isolated tmux server + helpers (used by reproduce.py and the test_*.py files).

Nothing here touches the user's tmux: the server lives on a temporary socket (tmux -S)
and the script is copied to a temporary directory.
"""
import fcntl
import importlib.util
import os
import pty
import re
import shutil
import struct
import sys
import subprocess
import tempfile
import termios
import threading
import time
import unittest
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
# SIDEBAR_SCRIPT allows running the tests against another copy of the script (e.g. the old HEAD)
SCRIPT = os.path.realpath(os.environ.get("SIDEBAR_SCRIPT") or os.path.join(HERE, "..", "tmux-sidebar"))
README = os.path.join(HERE, "..", "README.md")
SEP = "\x1f"
SGR = re.compile(r"\x1b\[([0-9;]*)m")
HOOKS = ["session-window-changed", "after-select-pane", "after-split-window",
         "window-linked", "window-unlinked", "after-kill-pane"]
WAKE_HOOKS = HOOKS + ["client-attached"]


class Server:
    """Own tmux server, with a copy of the script (the test's pkill only finds its own copies)."""

    def __init__(self, script=SCRIPT, hooks=False, shim=False, attached=True, conf=False):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="sbtest-"))
        self.sock = os.path.join(self.dir, "sock")
        self.script = os.path.join(self.dir, "tmux-sidebar")
        shutil.copy(script, self.script)
        os.chmod(self.script, 0o755)
        pkg = os.path.join(os.path.dirname(script), "sidebar")
        if os.path.isdir(pkg):
            shutil.copytree(pkg, os.path.join(self.dir, "sidebar"), ignore=shutil.ignore_patterns("__pycache__"))
        # the script calls "tmux" without -S: the TMUX in the environment points to this server
        self.env = {k: v for k, v in os.environ.items() if k != "TMUX_PANE"}
        self.env["TMUX"] = f"{self.sock},0,0"
        self._saved = None
        self._client = self._master = self._drain = None
        try:
            self.t("-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "140", "-y", "40", "sleep 100000")
            # sh does not read ~/.zshenv & co: the server's PATH (shim, fake bin) reaches the panes intact
            for o in (["base-index", "1"], ["@sidebar-width", "26"], ["focus-events", "on"], ["default-shell", "/bin/sh"]):
                self.t("set", "-g", *o)
            self.t("move-window", "-s", "t:0", "-t", "t:1")
            # the sidebar's error log (XDG_RUNTIME_DIR) stays in the test directory, never in the user's
            self.t("set-environment", "-g", "XDG_RUNTIME_DIR", self.dir)
            self.log = os.path.join(self.dir, "tmux.log")
            if shim:
                self._install_shim()
            if conf:
                # README first: its `set-hook -g` lines replace index 0 and would wipe the test's hooks
                self.source_readme()
            if hooks == "wake":
                # hooks recommended in the README: they only wake the visible sidebars
                for h in WAKE_HOOKS:
                    self.t("set-hook", "-g", h, f"run-shell -b \"{self.script} wake\"")
            elif hooks:
                # same as ~/.tmux.conf: each hook wakes all sidebars with SIGWINCH
                pat = f"[{self.script[0]}]{self.script[1:]} run"
                for h in HOOKS:
                    self.t("set-hook", "-g", h, f"run-shell -b \"pkill -WINCH -f '{pat}'\"")
            if attached:
                self.attach()
        except BaseException:
            self.close()
            raise

    def source_readme(self):
        """Applies the tmux.conf snippet from the README (the source of truth): the test uses the config the user copies."""
        with open(README) as f:
            # the block right after "In `~/.tmux.conf`:" (not just the first tmux block in the file)
            m = re.search(r"In `~/\.tmux\.conf`:\s*```tmux\n(.*?)```", f.read(), re.S)
        if not m:
            raise RuntimeError("tmux.conf snippet not found in the README")
        path = os.path.join(self.dir, "readme.conf")
        with open(path, "w") as f:
            f.write(m.group(1).replace("~/.local/bin/tmux-sidebar", self.script))
        r = subprocess.run(["tmux", "-S", self.sock, "source-file", path], capture_output=True, text=True)
        if r.returncode or r.stderr:
            raise RuntimeError(f"README snippet has an error: {r.stderr}")

    def click(self, x, y, button=0):
        """Click on the outer terminal (the client's pty): tmux treats it as a real mouse and runs the binds."""
        os.write(self._master, f"\x1b[<{button};{x};{y}M\x1b[<{button};{x};{y}m".encode())

    def attach(self):
        """Real client attached to a pty: without it the session is "detached" and no sidebar counts as visible."""
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 140, 0, 0))
        env = {k: v for k, v in self.env.items() if k != "TMUX"}
        env["TERM"] = "xterm-256color"
        self._client = subprocess.Popen(["tmux", "-S", self.sock, "attach", "-t", "t"], stdin=slave, stdout=slave,
                                        stderr=slave, env=env, start_new_session=True)
        os.close(slave)
        self._master = master

        def drain():
            try:
                while os.read(master, 65536):
                    pass
            except OSError:
                pass

        self._drain = threading.Thread(target=drain, daemon=True)
        self._drain.start()
        if not wait_until(lambda: self.t("display", "-p", "-t", "t", "#{session_attached}") == "1", timeout=5.0):
            raise RuntimeError("client did not attach")

    def detach(self):
        self.t("detach-client", "-s", "t")
        self._reap_client()

    def _reap_client(self):
        if self._client:
            try:
                self._client.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._client.kill()
            self._client = None
            self._drain.join(timeout=2)
            os.close(self._master)

    def _install_shim(self):
        """Fake `tmux` in the server's PATH: records (parent pid, pane, argv) and calls the real tmux.

        Only the panes of this server inherit the PATH (PATH of the client that creates the pane): the rest of the system does not change.
        """
        d = os.path.join(self.dir, "shim")
        os.mkdir(d)
        with open(os.path.join(d, "tmux"), "w") as f:
            f.write(f'#!/bin/sh\nprintf \'%s\\t%s\\t%s\\n\' "$PPID" "$TMUX_PANE" "$*" >> "{self.log}"\n'
                    f'exec {shutil.which("tmux")} "$@"\n')
        os.chmod(os.path.join(d, "tmux"), 0o755)
        self.set_path(f"{d}:{os.environ['PATH']}")

    def set_path(self, path):
        # tmux copies the PATH of the client that creates the pane (set-environment does not work for PATH): here the client is srv.sb()
        self.env["PATH"] = path

    def calls(self):
        """tmux calls made by the panes (needs shim=True): [(parent pid, pane, argv)]"""
        try:
            with open(self.log) as f:
                return [tuple(l.rstrip("\n").split("\t", 2)) for l in f if l.count("\t") == 2]
        except FileNotFoundError:
            return []

    def t(self, *args):
        r = subprocess.run(["tmux", "-S", self.sock, *args], capture_output=True, text=True)
        return r.stdout.rstrip("\n")

    def sb(self, *args):
        subprocess.run([self.script, *args], env=self.env, capture_output=True, text=True)

    def add_windows(self, n):
        for i in range(2, n + 1):
            self.t("new-window", "-d", "-t", f"t:{i}", "sleep 100000")
        for i in range(1, n + 1):
            self.t("select-pane", "-t", f"t:{i}.0", "-T", f"tab {i}")

    def sidebars(self):
        """{window index: sidebar pane}"""
        out = self.t("list-panes", "-s", "-t", "=t", "-F", f"#{{window_index}}{SEP}#{{pane_id}}{SEP}#{{@sidebar}}")
        res = {}
        for line in out.splitlines():
            idx, pid, flag = line.split(SEP)
            if flag == "1":
                res[int(idx)] = pid
        return res

    def script_panes(self):
        """ids of all panes whose start command is the script (sidebars, marked or not)"""
        out = self.t("list-panes", "-a", "-F", f"#{{pane_id}}{SEP}#{{pane_start_command}}")
        return {l.split(SEP)[0] for l in out.splitlines() if self.script in l}

    def wait_ready(self, n, timeout=8.0):
        end = time.time() + timeout
        while time.time() < end:
            sbs = self.sidebars()
            if len(sbs) == n and all(self.t("display", "-p", "-t", p, "#{@sidebar-ready}") == "1" for p in sbs.values()):
                return sbs
            time.sleep(0.05)
        raise RuntimeError(f"sidebars did not become ready: {self.sidebars()}")

    def capture(self, pane):
        return self.t("capture-pane", "-p", "-e", "-t", pane)

    def active_window_id(self):
        return self.t("display", "-p", "-t", "t:", "#{window_id}")

    def use_in_process(self):
        """Points this process's TMUX to the isolated server (to call the script as a module)."""
        self._saved = (os.environ.get("TMUX"), os.environ.get("TMUX_PANE"))
        os.environ["TMUX"] = f"{self.sock},0,0"
        os.environ.pop("TMUX_PANE", None)

    def load_module(self):
        """Loads the copy of the script as a module; its tmux() calls land on this server."""
        self.use_in_process()
        forget_package()
        loader = SourceFileLoader("sidebar_under_test", self.script)
        spec = importlib.util.spec_from_loader("sidebar_under_test", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod

    def close(self):
        self.t("kill-server")
        self._reap_client()
        shutil.rmtree(self.dir, ignore_errors=True)
        if self._saved:
            for k, v in zip(("TMUX", "TMUX_PANE"), self._saved):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            self._saved = None


def forget_package():
    """Each load of the script starts from scratch: the cached `sidebar` package would bring the state (HOVER, EMPTY_SINCE) from the previous load."""
    for name in [n for n in sys.modules if n == "sidebar" or n.startswith("sidebar.")]:
        del sys.modules[name]


def load_script(script=SCRIPT):
    """Loads the script as a module (without tmux): to test pure functions."""
    forget_package()
    loader = SourceFileLoader("sidebar_pure", script)
    spec = importlib.util.spec_from_loader("sidebar_pure", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def wait_until(fn, timeout=3.0, interval=0.03):
    """Repeats fn() until it returns something truthy; returns that value or the last (falsy) one on timeout."""
    end = time.time() + timeout
    v = fn()
    while not v and time.time() < end:
        time.sleep(interval)
        v = fn()
    return v


def highlighted(capture):
    """(index of the highlighted tab, row text) in the frame captured with -e."""
    for line in capture.splitlines():
        if any("7" in m.split(";") for m in SGR.findall(line)):
            text = SGR.sub("", line).strip()
            tok = text.split()[0] if text else ""
            return (int(tok) if tok.isdigit() else None), text
    return None, ""


def send(srv, pane, seq):
    srv.t("send-keys", "-t", pane, "-H", *(f"{ord(c):02x}" for c in seq))


def hover(srv, pane, y, x=5):
    send(srv, pane, f"\x1b[<35;{x};{y}M")


def mouse(srv, pane, y, x=5):
    # moves the mouse over the row (turns on the hover/x), presses and releases, as tmux delivers it with mouse on
    send(srv, pane, f"\x1b[<35;{x};{y}M\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m")


def stale_trial(srv, sbs, cur, target, limit=1.5):
    """Clicks tab `target` through the sidebar of `cur` and measures how long the new sidebar stays wrong."""
    mouse(srv, sbs[cur], y=target + 1)
    t0 = time.perf_counter()
    switched = wrong = None
    while time.perf_counter() - t0 < limit:
        out = srv.t("display", "-p", "-t", "t:", "#{window_index}", ";", "capture-pane", "-p", "-e", "-t", sbs[target])
        first, _, cap = out.partition("\n")
        dt = (time.perf_counter() - t0) * 1000
        if first.strip() != str(target):
            time.sleep(0.02)
            continue
        switched = switched if switched is not None else dt
        idx, text = highlighted(cap)
        if idx == target:
            return dict(ms=(dt - switched) if wrong else 0.0, wrong=wrong, switched=True)
        wrong = wrong or text or "(no highlighted row)"
        time.sleep(0.02)
    return dict(ms=None, wrong=wrong, switched=switched is not None)


class Base(unittest.TestCase):
    windows = 4
    shim = False

    def setUp(self):
        self.srv = Server(hooks=False, shim=self.shim)
        self.addCleanup(self.srv.close)
        self.srv.add_windows(self.windows)
        self.srv.sb("sync")
        self.sbs = self.srv.wait_ready(self.windows)
        self.srv.t("select-window", "-t", "t:1")
