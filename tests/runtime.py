#!/usr/bin/env python3
"""Runtime files (lock, log) and survival to errors. Always in an isolated tmux (see harness.py)."""
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Server, load_script, wait_until  # noqa: E402


class Survives(unittest.TestCase):
    """Item 8a: an error in the loop does not bring the sidebar down (the pane is born with exec: dead process = sidebar gone)."""

    def test_sidebar_survives_a_crash_in_the_loop_logs_it_and_recovers(self):
        srv = Server(hooks=False)
        self.addCleanup(srv.close)
        # real crash: the `tmux` binary vanishes for a moment (e.g. package upgrade) and subprocess raises FileNotFoundError
        bindir = os.path.join(srv.dir, "bin")
        os.mkdir(bindir)
        os.symlink(shutil.which("tmux"), os.path.join(bindir, "tmux"))
        os.symlink(os.path.realpath(sys.executable), os.path.join(bindir, "python3"))
        srv.set_path(bindir)  # only the panes of this server
        srv.add_windows(2)
        srv.sb("sync")
        sbs = srv.wait_ready(2)
        os.unlink(os.path.join(bindir, "tmux"))
        log = os.path.join(srv.dir, "tmux-sidebar.log")
        self.assertTrue(wait_until(lambda: os.path.exists(log), timeout=4.0),
                        f"no error in the log; live sidebars: {srv.sidebars()}")
        with open(log) as f:
            self.assertIn("FileNotFoundError", f.read())
        time.sleep(1.5)  # deliberate wait: if the loop were going to die, it would have died by now
        self.assertEqual(set(srv.sidebars()), {1, 2}, "a sidebar died from the error")
        # the cause goes away: the sidebar draws again by itself
        os.symlink(shutil.which("tmux"), os.path.join(bindir, "tmux"))
        real = [p for p in srv.t("list-panes", "-t", "t:1", "-F", "#{pane_id}").split() if p != sbs[1]][0]
        srv.t("select-pane", "-t", real, "-T", "after error")
        self.assertTrue(wait_until(lambda: "after error" in srv.capture(sbs[1]), timeout=4.0),
                        f"sidebar did not start drawing again:\n{srv.capture(sbs[1])}")


class SyncLock(unittest.TestCase):
    """The sync lock lives in $XDG_RUNTIME_DIR (or in the temp folder), without following a symlink or truncating."""

    def setUp(self):
        self.srv = Server(hooks=False)
        self.addCleanup(self.srv.close)
        self.dir = tempfile.mkdtemp(prefix="sblock-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.name = f"tmux-sidebar-{os.getuid()}.lock"

    def sync(self, **env):
        e = {k: v for k, v in self.srv.env.items() if k not in ("XDG_RUNTIME_DIR", "TMPDIR")}
        e.update(env)
        r = subprocess.run([self.srv.script, "sync"], env=e, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_lock_lives_in_xdg_runtime_dir_private_and_is_not_truncated(self):
        lock = os.path.join(self.dir, self.name)
        with open(lock, "w") as f:
            f.write("content")
        self.sync(XDG_RUNTIME_DIR=self.dir)
        self.assertEqual(open(lock).read(), "content", "sync truncated the lock file")
        os.unlink(lock)
        self.sync(XDG_RUNTIME_DIR=self.dir)
        self.assertEqual(os.stat(lock).st_mode & 0o777, 0o600)
        self.assertEqual(len(self.srv.sidebars()), 1, "sync did not create the sidebar")

    def test_planted_symlink_at_the_fallback_path_is_not_followed(self):
        # a guard, does not discriminate against HEAD: the old code ignored TMPDIR (lock fixed in /tmp), so the trap
        # planted here never hit it. The proof that the test catches the bug is the mutation (O_TRUNC without O_NOFOLLOW fails).
        victim = os.path.join(self.dir, "victim")
        with open(victim, "w") as f:
            f.write("important")
        os.symlink(victim, os.path.join(self.dir, self.name))
        self.sync(TMPDIR=self.dir)  # without XDG_RUNTIME_DIR: falls back to the temp folder
        self.assertEqual(open(victim).read(), "important", "sync truncated the symlink's target")
        self.assertEqual(len(self.srv.sidebars()), 1, "without the lock sync has to keep working")


class RuntimeDir(unittest.TestCase):
    """XDG_RUNTIME_DIR only counts if the folder exists: otherwise lock and log would land on an invalid path and fail silently."""

    def test_missing_xdg_runtime_dir_falls_back_to_tempdir(self):
        srv = Server(hooks=False)
        self.addCleanup(srv.close)
        tmp = tempfile.mkdtemp(prefix="sbrt-")
        self.addCleanup(shutil.rmtree, tmp, True)
        env = {k: v for k, v in srv.env.items() if k != "XDG_RUNTIME_DIR"}
        env.update(XDG_RUNTIME_DIR=os.path.join(tmp, "missing"), TMPDIR=tmp)
        r = subprocess.run([srv.script, "sync"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(tmp, f"tmux-sidebar-{os.getuid()}.lock")),
                        f"the lock did not go to the temp folder: {os.listdir(tmp)}")

    def test_runtime_path_unit(self):
        mod = load_script()
        d = tempfile.mkdtemp(prefix="sbrt-")
        self.addCleanup(shutil.rmtree, d, True)
        old = os.environ.get("XDG_RUNTIME_DIR")
        self.addCleanup(lambda: os.environ.pop("XDG_RUNTIME_DIR", None) if old is None else os.environ.update(XDG_RUNTIME_DIR=old))
        os.environ["XDG_RUNTIME_DIR"] = d
        self.assertEqual(mod.runtime_path("x"), os.path.join(d, "x"))
        os.environ["XDG_RUNTIME_DIR"] = os.path.join(d, "missing")
        self.assertEqual(mod.runtime_path("x"), os.path.join(tempfile.gettempdir(), "x"))


class LogFile(unittest.TestCase):
    """Item 8a: the log opens without following a symlink and does not grow without limit."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="sblog-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        old = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.dir
        self.addCleanup(lambda: os.environ.pop("XDG_RUNTIME_DIR", None) if old is None else os.environ.update(XDG_RUNTIME_DIR=old))
        self.mod = load_script()
        self.log = os.path.join(self.dir, "tmux-sidebar.log")

    def fail(self, msg="x"):
        try:
            raise ValueError(msg)
        except ValueError:
            self.mod.log_error()

    def test_planted_symlink_is_not_followed(self):
        target = os.path.join(self.dir, "target")
        open(target, "w").close()
        os.symlink(target, self.log)
        self.fail()  # must not raise
        self.assertEqual(os.path.getsize(target), 0, "the log wrote through the symlink")

    def test_new_log_is_private(self):
        self.fail()
        self.assertEqual(os.stat(self.log).st_mode & 0o777, 0o600)

    def test_log_is_capped(self):
        with open(self.log, "w") as f:
            f.write("x" * 300_000)
        self.fail("alternate")
        self.assertLess(os.path.getsize(self.log), 256 * 1024, "log went over the limit")
        with open(self.log) as f:
            self.assertIn("ValueError: alternate", f.read())


class DeadTty(unittest.TestCase):
    """Item 8a: if the tty is gone (EOF/EIO) the sidebar exits instead of spinning forever in the error handling."""

    def test_sidebar_exits_when_its_pty_is_closed(self):
        srv = Server(hooks=False)
        self.addCleanup(srv.close)
        master, slave = pty.openpty()
        env = dict(srv.env, TMUX_PANE=srv.t("display", "-p", "-t", "t:1", "#{pane_id}"))
        # SIGHUP ignored (inherited through exec): without this the kernel would kill the process and there would be nothing to test
        proc = subprocess.Popen(["sh", "-c", f'trap "" HUP; exec {srv.script} run'], stdin=slave, stdout=slave,
                                stderr=subprocess.DEVNULL, env=env, start_new_session=True)
        self.addCleanup(proc.kill)
        os.close(slave)
        self.assertTrue(wait_until(lambda: b"\x1b[?1049h" in os.read(master, 65536), timeout=4.0), "sidebar did not start")
        time.sleep(0.5)  # deliberate wait: lets the first draw finish
        os.close(master)  # the terminal side goes away
        try:
            proc.wait(timeout=4.0)
        except subprocess.TimeoutExpired:
            self.fail("the sidebar stayed alive after the tty closed")


if __name__ == "__main__":
    unittest.main()
