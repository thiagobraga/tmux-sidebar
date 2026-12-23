#!/usr/bin/env python3
"""Hidden and detached sidebars, and who gets woken. Always in an isolated tmux (see harness.py)."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import SEP, Server, load_script, wait_until  # noqa: E402


class HiddenSidebars(unittest.TestCase):
    """Item 4: a hidden sidebar does not run list-panes for nothing; `wake` only wakes the visible ones."""

    def setUp(self):
        self.srv = Server(hooks=False, shim=True)
        self.addCleanup(self.srv.close)
        self.srv.add_windows(3)
        self.srv.sb("sync")
        self.sbs = self.srv.wait_ready(3)
        self.srv.t("select-window", "-t", "t:1")
        time.sleep(0.3)  # deliberate wait: lets any initial draw settle before counting

    def listings(self, pane, since):
        return [c for c in self.srv.calls()[since:] if c[1] == pane and c[2].startswith("list-panes")]

    def test_hidden_sidebars_do_not_list_panes_on_idle_ticks(self):
        srv = self.srv
        start = len(srv.calls())
        time.sleep(3.3)  # deliberate wait: >= 3 ticks of 1 s without any event
        hidden = [len(self.listings(self.sbs[i], start)) for i in (2, 3)]
        visible = len(self.listings(self.sbs[1], start))
        self.assertGreaterEqual(visible, 2, "the visible sidebar should keep updating every 1 s")
        self.assertEqual(hidden, [0, 0], f"hidden sidebars ran list-panes: {hidden}")

    def test_hidden_sidebar_probes_rarely(self):
        srv = self.srv
        start = len(srv.calls())
        time.sleep(3.3)  # deliberate wait: with a probe every 5 s at most one fits in this interval
        probes = [len([c for c in srv.calls()[start:] if c[1] == self.sbs[i] and "window_active" in c[2]]) for i in (2, 3)]
        self.assertLessEqual(max(probes), 1, f"too many visibility probes in the hidden ones: {probes}")

    def test_hidden_sidebar_redraws_within_probe_interval_after_becoming_visible_without_hooks(self):
        srv = self.srv
        bound = load_script().HIDDEN_PROBE
        real = [p for p in srv.t("list-panes", "-t", "t:3", "-F", "#{pane_id}").split() if p != self.sbs[3]][0]
        time.sleep(1.2)  # the sidebar of window 2 has already been hidden for more than one tick
        srv.t("select-pane", "-t", real, "-T", "changed hidden")
        srv.t("select-window", "-t", "t:2")
        self.assertTrue(wait_until(lambda: "changed hidden" in srv.capture(self.sbs[2]), timeout=bound + 2.0),
                        f"sidebar did not redraw on becoming visible:\n{srv.capture(self.sbs[2])}")

    def test_wake_signals_only_the_visible_sidebar(self):
        srv = self.srv
        # syncs with the visible one's tick: it has just listed, the next one only comes in ~1 s
        n = len(srv.calls())
        self.assertTrue(wait_until(lambda: self.listings(self.sbs[1], n), timeout=2.5), "visible one did not list")
        start = len(srv.calls())
        srv.sb("wake")
        self.assertTrue(wait_until(lambda: self.listings(self.sbs[1], start), timeout=0.6),
                        "wake did not wake the visible sidebar")
        time.sleep(0.4)  # deliberate wait: if wake signaled the hidden ones, they would list in this interval
        self.assertEqual([len(self.listings(self.sbs[i], start)) for i in (2, 3)], [0, 0],
                         "wake woke a hidden sidebar")


class DetachedSessions(unittest.TestCase):
    """Session without an attached client: its active window is not "visible" (neither `wake` nor the tick touches it)."""

    def setUp(self):
        self.srv = Server(hooks=False, shim=True)  # client attached to session t
        self.addCleanup(self.srv.close)
        srv = self.srv
        srv.t("new-session", "-d", "-s", "u", "-x", "140", "-y", "40", "sleep 100000")
        srv.sb("sync")
        self.sb_t = srv.wait_ready(1)[1]
        self.sb_u = [p for p in srv.t("list-panes", "-s", "-t", "=u", "-F", f"#{{pane_id}}{SEP}#{{@sidebar}}").splitlines()
                     if p.endswith(SEP + "1")][0].split(SEP)[0]
        self.assertTrue(wait_until(lambda: srv.t("display", "-p", "-t", self.sb_u, "#{@sidebar-ready}") == "1"))
        time.sleep(0.3)  # deliberate wait: the initial draw settles before counting

    def listings(self, pane, since):
        return [c for c in self.srv.calls()[since:] if c[1] == pane and c[2].startswith("list-panes")]

    def test_detached_session_sidebar_does_not_list_panes_on_idle_ticks(self):
        start = len(self.srv.calls())
        time.sleep(3.3)  # deliberate wait: >= 3 ticks of 1 s without an event
        self.assertGreaterEqual(len(self.listings(self.sb_t, start)), 2, "the sidebar of the attached session should update")
        self.assertEqual(len(self.listings(self.sb_u, start)), 0, "sidebar of a session without a client ran list-panes")

    def test_wake_skips_detached_session(self):
        srv = self.srv
        n = len(srv.calls())
        self.assertTrue(wait_until(lambda: self.listings(self.sb_t, n), timeout=2.5))
        start = len(srv.calls())  # the attached one has just listed: the next tick only comes in ~1 s
        srv.sb("wake")
        self.assertTrue(wait_until(lambda: self.listings(self.sb_t, start), timeout=0.6), "wake did not wake the attached one")
        time.sleep(0.4)  # deliberate wait: if wake signaled the session without a client, it would list in this interval
        self.assertEqual(len(self.listings(self.sb_u, start)), 0, "wake woke the sidebar of a session without a client")

    def test_session_that_loses_its_client_stops_listing(self):
        self.srv.detach()
        time.sleep(1.6)  # deliberate wait: the sidebar only finds out on the next tick that it became hidden
        start = len(self.srv.calls())
        time.sleep(3.3)
        self.assertEqual(len(self.listings(self.sb_t, start)), 0, "sidebar of the detached session keeps listing")


class ReattachHook(unittest.TestCase):
    """README: the client-attached -> wake hook redraws at once when the session has a client again."""

    def test_reattach_redraws_at_once_with_the_hook(self):
        srv = Server(hooks="wake")
        self.addCleanup(srv.close)
        srv.add_windows(2)
        srv.sb("sync")
        sbs = srv.wait_ready(2)
        srv.t("select-window", "-t", "t:1")
        srv.detach()
        time.sleep(1.6)  # deliberate wait: the sidebar finds out it became hidden
        real = [p for p in srv.t("list-panes", "-t", "t:2", "-F", "#{pane_id}").split() if p != sbs[2]][0]
        srv.t("select-pane", "-t", real, "-T", "changed detached")
        time.sleep(0.5)
        self.assertNotIn("changed detached", srv.capture(sbs[1]), "the sidebar without a client should not redraw")
        srv.attach()
        self.assertTrue(wait_until(lambda: "changed detached" in srv.capture(sbs[1]), timeout=1.5),
                        "reattaching did not wake the sidebar (client-attached hook)")


if __name__ == "__main__":
    unittest.main()
