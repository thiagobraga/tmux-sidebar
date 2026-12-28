#!/usr/bin/env python3
"""Drawn frame: stale frame, @sidebar race, moved window, narrow window. Always in an isolated tmux (see harness.py)."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Base, SGR, Server, hover, highlighted, mouse, stale_trial, wait_until  # noqa: E402


class StaleFrame(Base):
    """Item 1: the frame kept in the hidden sidebar has to be correct when the window comes back."""

    def test_destination_sidebar_shows_own_tab_highlighted_right_after_switch(self):
        cur = 1
        for target in (3, 2, 4, 1):
            r = stale_trial(self.srv, self.sbs, cur, target)
            self.assertTrue(r["switched"], f"click {cur}->{target} did not switch window")
            self.assertIsNone(r["wrong"], f"click {cur}->{target}: stale frame in the new sidebar: {r['wrong']!r}")
            cur = target

    def test_hidden_sidebar_frame_highlights_own_window_and_has_no_hover_mark(self):
        mouse(self.srv, self.sbs[1], y=3)  # clicks tab 3 through the sidebar of window 1
        self.assertTrue(wait_until(lambda: self.srv.t("display", "-p", "-t", "t:", "#{window_index}") == "3"))

        def settled():
            cap = self.srv.capture(self.sbs[1])
            return cap if "×" not in cap else None
        cap = wait_until(settled, timeout=3.0)
        self.assertTrue(cap, f"hidden frame of window 1 still has the hover x:\n{self.srv.capture(self.sbs[1])}")
        idx, text = highlighted(cap)
        self.assertEqual(idx, 1, f"hidden frame of window 1 highlights {text!r}, not its own tab")

    def test_render_highlights_the_window_of_the_sidebar_not_the_active_one(self):
        mod = self.srv.load_module()
        rows = []
        lines = mod.render("t", rows, 26, self.sbs[3], {})  # the active window is 1; the sidebar is the one of 3
        marked = [SGR.sub("", ln).strip() for ln in lines if "\x1b[7m" in ln]
        self.assertEqual(len(marked), 1, marked)
        self.assertTrue(marked[0].startswith("3"), f"highlighted {marked[0]!r}")


class HiddenList(Base):
    """A hidden sidebar holds the current tab list: tmux shows that frame as soon as the window comes back."""

    def frame(self, index):
        return SGR.sub("", self.srv.capture(self.sbs[index]))

    def test_renamed_tab_reaches_the_hidden_sidebars(self):
        self.srv.t("select-pane", "-t", "t:4.1", "-T", "renamed")
        for i in (2, 3, 4):
            self.assertTrue(wait_until(lambda: "renamed" in self.frame(i)),
                            f"hidden sidebar {i} kept the old list:\n{self.frame(i)}")

    def test_closed_tab_leaves_the_hidden_sidebars(self):
        self.srv.t("kill-window", "-t", "t:4")
        for i in (2, 3):
            self.assertTrue(wait_until(lambda: "tab 4" not in self.frame(i)),
                            f"hidden sidebar {i} still lists the closed tab:\n{self.frame(i)}")


class Header(Base):
    def test_list_starts_on_the_first_row_without_a_header(self):
        mod = self.srv.load_module()
        rows = []
        lines = mod.render("t", rows, 26, self.sbs[1], {})
        self.assertTrue(SGR.sub("", lines[0]).startswith("1"), lines[0])
        self.assertEqual(rows[0][0], "pane")


class SidebarRace(unittest.TestCase):
    """Item 2: during creation the sidebar can never show up as a tab in the rendered list."""

    def test_pane_started_by_the_script_without_flag_is_not_a_tab(self):
        # deterministic: reproduces the in-between moment of the race (sidebar pane already exists, @sidebar not yet)
        srv = Server(hooks=False)
        self.addCleanup(srv.close)
        mod = srv.load_module()
        fake = srv.t("split-window", "-d", "-h", "-P", "-F", "#{pane_id}", "-t", "t:1",
                     "sh -c 'sleep 100000 # tmux-sidebar run'")
        self.assertTrue(fake.startswith("%"), fake)
        self.assertEqual(srv.t("display", "-p", "-t", fake, "#{@sidebar}"), "", "the pane has to be without the mark")
        wins = mod.snapshot("t")
        listed = [p["id"] for w in wins for p in w["panes"]]
        self.assertNotIn(fake, listed, "pane started by the script (without @sidebar) listed as a tab")
        rows = []
        mod.render("t", rows, 26)
        self.assertEqual(len([r for r in rows if r and r[0] == "pane"]), 1, rows)

    def run_creations(self, how, n=6):
        # stress test: only fails if the race fires (the deterministic case is above)
        srv = Server(hooks=False)
        self.addCleanup(srv.close)
        mod = srv.load_module()
        listed, stop = set(), threading.Event()

        def watch():
            while not stop.is_set():
                for w in mod.snapshot("t"):
                    listed.update(p["id"] for p in w["panes"])

        th = threading.Thread(target=watch, daemon=True)
        th.start()
        try:
            for _ in range(n):
                if how == "sync":
                    srv.t("new-window", "-d", "-t", "t:", "sleep 100000")
                    srv.sb("sync")
                else:
                    srv.sb("new", "/tmp")
            time.sleep(0.2)
        finally:
            stop.set()
            th.join()
        made = srv.script_panes()
        self.assertGreaterEqual(len(made), n, "sidebars were not created")
        self.assertEqual(made & listed, set(), f"sidebar listed as a tab during creation ({how})")

    def test_sync_never_lists_new_sidebar_as_tab(self):
        self.run_creations("sync")

    def test_new_never_lists_new_sidebar_as_tab(self):
        self.run_creations("new")


class MovedToAnotherSession(Base):
    """A sidebar whose window moves to another session starts listing the tabs of the new session (it used to freeze)."""
    windows = 2

    def test_sidebar_follows_its_window_to_another_session(self):
        srv = self.srv
        srv.t("new-session", "-d", "-s", "u", "-x", "140", "-y", "40", "sleep 100000")
        srv.t("select-pane", "-t", "u:1.0", "-T", "tab of u")
        srv.t("move-window", "-d", "-s", "t:2", "-t", "u:")
        # the client goes to the new session, on the moved window: only then is its sidebar visible and drawing
        srv.t("switch-client", "-t", "u")
        srv.t("select-window", "-t", "u:2")
        srv.sb("wake")
        self.assertEqual(srv.t("display", "-p", "-t", self.sbs[2], "#{session_name}"), "u")
        self.assertTrue(wait_until(lambda: "tab of u" in srv.capture(self.sbs[2]), timeout=3.0),
                        f"sidebar of the moved window still has the old session's list:\n{srv.capture(self.sbs[2])}")
        self.assertNotIn("tab 1", SGR.sub("", srv.capture(self.sbs[2])))


class NarrowWindow(Base):
    """Item 7: if tmux cannot reach @sidebar-width (narrow window) the sidebar keeps drawing."""
    windows = 1
    shim = True

    def test_resize_is_requested_once_not_on_every_draw(self):
        srv = self.srv
        srv.t("resize-window", "-t", "t:1", "-x", "24")
        srv.t("resize-pane", "-t", self.sbs[1], "-x", "20")

        def resizes(since=0):
            return [c for c in srv.calls()[since:] if c[1] == self.sbs[1] and c[2].startswith("resize-pane")]
        self.assertTrue(wait_until(resizes, timeout=3.0), "the sidebar did not even try to reach the requested width")
        time.sleep(0.5)  # deliberate wait: lets the request and the redraw it causes settle
        start = len(srv.calls())
        for y in (1, 2, 1, 2):
            hover(srv, self.sbs[1], y=y)  # each row change redraws
            time.sleep(0.05)
        time.sleep(2.5)  # deliberate wait: >= 2 ticks of 1 s without an event
        self.assertEqual(len(resizes(start)), 0, f"resize-pane repeated without the width or the window changing: {resizes(start)}")

    def test_sidebar_keeps_drawing_when_it_cannot_reach_the_wanted_width(self):
        srv = self.srv
        srv.t("resize-window", "-t", "t:1", "-x", "24")  # 24 < 26 (requested width) + 1 + real pane
        srv.t("resize-pane", "-t", self.sbs[1], "-x", "20")  # the sidebar fits, but does not reach 26
        self.assertTrue(wait_until(lambda: int(srv.t("display", "-p", "-t", self.sbs[1], "#{pane_width}")) < 26),
                        "the narrow window did not shrink the sidebar")
        real = [p for p in srv.t("list-panes", "-t", "t:1", "-F", "#{pane_id}").split() if p != self.sbs[1]][0]
        srv.t("select-pane", "-t", real, "-T", "fresh title")
        w = srv.t("display", "-p", "-t", self.sbs[1], "#{pane_width}")
        self.assertTrue(wait_until(lambda: "fresh" in srv.capture(self.sbs[1]), timeout=3.0),
                        f"sidebar frozen in the narrow window ({w} columns):\n{srv.capture(self.sbs[1])}")


if __name__ == "__main__":
    unittest.main()
