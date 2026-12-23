#!/usr/bin/env python3
"""Windows: new, prune, tmux hooks and keyboard navigation. Always in an isolated tmux (see harness.py)."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import SEP, Server, wait_until  # noqa: E402


class NewWhenDisabled(unittest.TestCase):
    """`new` with the sidebar turned off creates just one normal window in the directory and selects it."""

    def test_new_creates_plain_selected_window_in_path(self):
        srv = Server(hooks=False)
        self.addCleanup(srv.close)
        srv.t("set", "-g", "@sidebar-enabled", "off")
        srv.sb("sync")
        self.assertEqual(srv.sidebars(), {})
        path = os.path.realpath(tempfile.mkdtemp(prefix="sbnew-"))
        self.addCleanup(shutil.rmtree, path, True)
        srv.sb("new", path)
        self.assertEqual(srv.t("list-windows", "-t", "t", "-F", "#{window_index}"), "1\n2")
        self.assertEqual(srv.t("display", "-p", "-t", "t:", "#{window_index}"), "2", "the new window was not selected")
        self.assertEqual(srv.t("display", "-p", "-t", "t:2", "#{pane_current_path}"), path)
        self.assertEqual(srv.t("list-panes", "-t", "t:2", "-F", "#{pane_id}").count("%"), 1, "new window with more than one pane")
        self.assertEqual(srv.script_panes(), set(), "created a sidebar with @sidebar-enabled off")


class Prune(unittest.TestCase):
    """`prune` (resurrect hook): closes the restored panes that became a shell titled "sidebar" and rebuilds the sidebars."""

    def test_prune_kills_restored_shell_titled_sidebar_keeps_real_sidebars_then_syncs(self):
        srv = Server(hooks=False)
        self.addCleanup(srv.close)
        srv.add_windows(2)
        srv.sb("sync")
        sbs = srv.wait_ready(2)
        # window 2 as restored: shell titled "sidebar" and without the @sidebar mark
        fake = srv.t("split-window", "-d", "-h", "-P", "-F", "#{pane_id}", "-t", "t:2", "sleep 100000")
        srv.t("select-pane", "-t", fake, "-T", "sidebar")
        # real sidebar still without the mark (mid-creation): titled "sidebar", start command of the script
        young = srv.t("new-window", "-d", "-t", "t:3", "-P", "-F", "#{pane_id}", "sh -c 'sleep 100000 # tmux-sidebar run'")
        srv.t("select-pane", "-t", young, "-T", "sidebar")
        srv.t("new-window", "-d", "-t", "t:4", "sleep 100000")  # window without any sidebar
        srv.sb("prune")
        panes = srv.t("list-panes", "-a", "-F", "#{pane_id}").split()
        self.assertNotIn(fake, panes, "the restored shell titled sidebar was not closed")
        self.assertIn(young, panes, "prune killed a pane that is a real sidebar (just without the mark yet)")
        for i in (1, 2):
            self.assertIn(sbs[i], panes, f"prune killed the real sidebar of window {i}")
        self.assertTrue(wait_until(lambda: set(srv.sidebars()) == {1, 2, 4}, timeout=4.0),
                        f"prune did not rebuild the sidebars: {srv.sidebars()}")


class WindowHooks(unittest.TestCase):
    """README: a window created by break-pane/move-window/link-window also gets a sidebar (window-linked hook)."""

    def test_break_pane_window_gets_a_sidebar(self):
        srv = Server(conf=True)
        self.addCleanup(srv.close)
        srv.wait_ready(1)
        extra = srv.t("split-window", "-d", "-P", "-F", "#{pane_id}", "-t", "t:1", "sleep 100000")
        srv.t("break-pane", "-d", "-s", extra)
        self.assertEqual(srv.t("display", "-p", "-t", extra, "#{window_index}"), "2")
        try:
            sbs = srv.wait_ready(2)
        except RuntimeError as e:
            self.fail(f"window created by break-pane was left without a sidebar: {e}")
        self.assertEqual(set(sbs), {1, 2})

    def test_new_with_the_hooks_live_ends_with_exactly_one_sidebar(self):
        # M-t: `new` creates the window and window-linked runs sync while new() is still setting up the sidebar
        srv = Server(conf=True)
        self.addCleanup(srv.close)
        srv.wait_ready(1)
        path = tempfile.mkdtemp(prefix="sbnew-")
        self.addCleanup(shutil.rmtree, path, True)
        env = dict(srv.env, TMUX_PANE=srv.t("display", "-p", "-t", "t:1", "#{pane_id}"))
        r = subprocess.run([srv.script, "new", path], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(srv.t("display", "-p", "-t", "t:", "#{window_index}"), "2")
        time.sleep(1.0)  # deliberate wait: gives the hook's sync (run-shell -b) time to finish and create a second sidebar
        in_new = [p for p in srv.script_panes() if srv.t("display", "-p", "-t", p, "#{window_index}") == "2"]
        self.assertEqual(len(in_new), 1, f"new window with {len(in_new)} sidebars: {in_new}")
        self.assertEqual(set(srv.sidebars()), {1, 2})


class NavKeys(unittest.TestCase):
    """Alt+Up / Alt+Down: walks through the panes of the window and, past the last one, through the next tab."""

    def setUp(self):
        self.srv = Server(hooks=False, attached=False)
        self.addCleanup(self.srv.close)
        srv = self.srv
        srv.t("new-window", "-d", "-t", "t:2", "sleep 100000")
        srv.t("new-window", "-d", "-t", "t:3", "sleep 100000")
        srv.t("split-window", "-d", "-h", "-t", "t:1", "sleep 100000")  # tab 1: two real panes
        srv.sb("sync")
        self.sbs = srv.wait_ready(3)
        self.reals = {}
        for i in (1, 2, 3):
            out = srv.t("list-panes", "-t", f"t:{i}", "-F", f"#{{pane_id}}{SEP}#{{@sidebar}}").splitlines()
            self.reals[i] = [l.split(SEP)[0] for l in out if l.endswith(SEP)]
        self.assertEqual([len(self.reals[i]) for i in (1, 2, 3)], [2, 1, 1], self.reals)

    def go(self, window, pane):
        self.srv.t("select-window", "-t", f"t:{window}")
        self.srv.t("select-pane", "-t", self.reals[window][pane])

    def where(self):
        out = self.srv.t("display", "-p", "-t", "t:", f"#{{window_index}}{SEP}#{{pane_id}}").split(SEP)
        return int(out[0]), out[1]

    def nav(self, direction):
        self.srv.sb("nav", direction)

    def test_down_goes_to_next_pane_of_the_window(self):
        self.go(1, 0)
        self.nav("next")
        self.assertEqual(self.where(), (1, self.reals[1][1]))

    def test_down_on_last_pane_goes_to_first_pane_of_next_tab(self):
        self.go(1, 1)
        self.nav("next")
        self.assertEqual(self.where(), (2, self.reals[2][0]))

    def test_down_on_last_tab_wraps_to_first_pane_of_first_tab(self):
        self.go(3, 0)
        self.nav("next")
        self.assertEqual(self.where(), (1, self.reals[1][0]))

    def test_up_goes_to_previous_pane_of_the_window(self):
        self.go(1, 1)
        self.nav("prev")
        self.assertEqual(self.where(), (1, self.reals[1][0]))

    def test_up_on_first_pane_goes_to_last_pane_of_previous_tab(self):
        self.go(2, 0)
        self.nav("prev")
        self.assertEqual(self.where(), (1, self.reals[1][1]))

    def test_up_on_first_tab_wraps_to_last_pane_of_last_tab(self):
        self.go(1, 0)
        self.nav("prev")
        self.assertEqual(self.where(), (3, self.reals[3][0]))

    def test_never_focuses_a_sidebar(self):
        self.go(1, 0)
        for direction in ("next",) * 6 + ("prev",) * 6:
            self.nav(direction)
            self.assertNotIn(self.where()[1], self.sbs.values())

    def test_moves_the_session_of_the_given_pane_not_the_most_recent_one(self):
        # the run-shell of a bind has no TMUX_PANE: without the pane tmux picks the most recent session
        srv = self.srv
        self.go(1, 0)
        srv.t("new-session", "-d", "-s", "zz", "sleep 100000")
        srv.sb("nav", "next", self.reals[1][0])
        self.assertEqual(self.where(), (1, self.reals[1][1]))

    def test_readme_binds_alt_up_and_alt_down(self):
        srv = Server(conf=True, attached=False)
        self.addCleanup(srv.close)
        keys = srv.t("list-keys", "-T", "root")
        self.assertRegex(keys, r"M-Down\s.*tmux-sidebar nav next #\{pane_id\}")
        self.assertRegex(keys, r"M-Up\s.*tmux-sidebar nav prev #\{pane_id\}")


if __name__ == "__main__":
    unittest.main()
