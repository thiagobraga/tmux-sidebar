#!/usr/bin/env python3
"""Mouse: clicks, hover, wheel and input parsing. Always in an isolated tmux (see harness.py)."""
import os
import signal
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Base, SEP, SGR, Server, hover, load_script, mouse, send, wait_until  # noqa: E402


class ClickRows(Base):
    """Item 3: the click acts on the tab shown on screen, not on the newer list that was not drawn.

    Truly frozen screen: the sidebar of window 1 is hidden (tmux keeps its last frame), the list changes,
    and window 1 becomes visible again with the sidebar process stopped (SIGSTOP): the screen shows the stale frame and the
    click arrives before any redraw. (This test used to freeze the screen by moving the sidebar to another session.)
    """
    windows = 3
    shim = True

    def listings(self, since):
        return [c for c in self.srv.calls()[since:] if c[1] == self.sbs[1] and c[2].startswith("list-panes")]

    def test_click_acts_on_row_shown_on_screen(self):
        srv = self.srv
        ids = {i: srv.t("display", "-p", "-t", f"t:{i}", "#{window_id}") for i in (1, 2, 3)}
        pid = int(srv.t("display", "-p", "-t", self.sbs[1], "#{pane_pid}"))
        srv.t("select-window", "-t", "t:2")  # the sidebar of window 1 becomes hidden
        # counts only after the switch: a list-panes from a tick before it still sees window 1 as visible
        n = len(srv.calls())
        # it draws once when it finds out it became hidden (the frame kept by tmux)
        self.assertTrue(wait_until(lambda: self.listings(n), timeout=2.5), "the sidebar did not notice it became hidden")
        # new window in front: the new list shifts all rows, the kept frame is still the old one
        srv.t("new-window", "-d", "-b", "-t", "t:1", "sleep 100000")
        # bounded wait, with no observable signal when it is right: hidden, the sidebar no longer lists the panes
        # (only an old script, which listed on every tick, would update the rows without redrawing)
        n = len(srv.calls())
        # warm-up only, not asserted: here the right result is "did not list" (HiddenSidebars already proves that); what
        # matters is giving an old script, which lists on every tick, time to update the rows. Written this way the full
        # wait (2.5 s) only happens with the correct script; with the old one it ends on the first tick.
        wait_until(lambda: self.listings(n), timeout=2.5)
        os.kill(pid, signal.SIGSTOP)
        self.addCleanup(os.kill, pid, signal.SIGCONT)
        srv.t("select-window", "-t", ids[1])  # back: tmux shows the stale frame and the process does not redraw
        screen = srv.capture(self.sbs[1]).splitlines()
        self.assertIn("tab 2", SGR.sub("", screen[2]), f"the screen should show the old list:\n{screen[:6]}")
        send(srv, self.sbs[1], "\x1b[<0;5;3M\x1b[<0;5;3m")  # clicks the row that the screen shows as "tab 2"
        os.kill(pid, signal.SIGCONT)
        self.assertTrue(wait_until(lambda: srv.active_window_id() == ids[2], timeout=3.0),
                        f"click acted on another tab: active window {srv.active_window_id()}, expected {ids[2]} (tab 2)")


class ClickBinding(unittest.TestCase):
    """README: a mouse click on the sidebar must not focus the sidebar (the default MouseDown1Pane does select-pane first).

    Real mouse: the click enters through the client's pty and goes through the tmux binds (send-keys -H does not).
    The tmux.conf snippet comes from the README (Server(conf=True)).
    """

    def setUp(self):
        self.srv = Server(conf=True)
        self.addCleanup(self.srv.close)
        srv = self.srv
        srv.add_windows(3)
        self.sbs = srv.wait_ready(3)  # the sidebars are born from the README hooks
        srv.t("select-window", "-t", "t:1")
        self.log = os.path.join(srv.dir, "selected.log")
        # each select-pane records the chosen pane (the hook is appended: the README one is still there)
        srv.t("set-hook", "-ga", "after-select-pane", f'run-shell "echo #{{pane_id}} >> {self.log}"')
        self.real = {i: [p for p in srv.t("list-panes", "-t", f"t:{i}", "-F", "#{pane_id}").split() if p != self.sbs[i]][0]
                     for i in (1, 2, 3)}

    def selected(self):
        try:
            with open(self.log) as f:
                return f.read().split()
        except FileNotFoundError:
            return []

    def test_click_on_tab_selects_it_without_focusing_the_sidebar(self):
        srv = self.srv
        self.assertEqual(srv.t("display", "-p", "-t", "t:1", "#{pane_id}"), self.real[1])
        srv.click(5, 4)  # row of tab 3 (1 is the header)
        self.assertTrue(wait_until(lambda: srv.t("display", "-p", "-t", "t:", "#{window_index}") == "3", timeout=4.0),
                        "the click did not select tab 3")
        # the default bind's select-pane runs before the sidebar sees the click: with tab 3 active it would already be in the record
        self.assertNotIn(self.sbs[1], self.selected(), "the sidebar became the active pane during the click")

    def test_middle_click_closes_tab_without_focusing_the_sidebar(self):
        srv = self.srv
        srv.click(5, 4, button=1)  # middle click on tab 3
        self.assertTrue(wait_until(lambda: 3 not in srv.sidebars(), timeout=4.0), "the middle click did not close tab 3")
        self.assertNotIn(self.sbs[1], self.selected(), "the sidebar became the active pane during the middle click")

    def test_click_on_real_pane_still_focuses_it_when_the_sidebar_is_active(self):
        # the bind's #{@sidebar} format applies to the clicked pane, not to the active one
        srv = self.srv
        srv.t("set", "-g", "focus-events", "off")  # otherwise the sidebar gives the focus back by itself and does not stay active
        srv.t("select-pane", "-t", self.sbs[1])
        self.assertEqual(srv.t("display", "-p", "-t", self.sbs[1], "#{pane_active}"), "1")
        srv.click(70, 10)
        self.assertTrue(wait_until(lambda: srv.t("display", "-p", "-t", "t:1", "#{pane_id}") == self.real[1], timeout=3.0),
                        "the click on the real pane did not focus it (the bind evaluated the active pane, not the clicked one)")


class HoverIdle(Base):
    """Item 4: the hover x goes away by itself when the mouse stops sending events."""
    windows = 2

    def test_hover_mark_clears_after_idle(self):
        srv = self.srv
        hover(srv, self.sbs[1], y=2)
        self.assertTrue(wait_until(lambda: "×" in srv.capture(self.sbs[1]), timeout=2.0), "hover did not show the x")
        t0 = time.time()
        time.sleep(0.8)  # deliberate wait: the assertion below is itself "still shows 0.8 s after the last event"
        self.assertIn("×", srv.capture(self.sbs[1]), "x went away too early")
        gone = wait_until(lambda: "×" not in srv.capture(self.sbs[1]), timeout=5.0)
        self.assertTrue(gone, "hover x got stuck after the mouse stopped")
        self.assertLess(time.time() - t0, 4.5)


class SplitInput(unittest.TestCase):
    """Item 9: a mouse sequence split between two reads must not lose the click.

    Pure function tests only: an integration test with `sleep` between the halves does not prove that the process
    read it in two parts (tmux can join the bytes), so it does not exist. We cover every split point.
    """

    def test_parse_input_keeps_incomplete_prefix_at_every_split(self):
        mod = load_script()
        seq = "\x1b[<35;12;1M"
        for i in range(1, len(seq)):
            ev1, rest = mod.parse_input(seq[:i])
            self.assertEqual(ev1, [], f"premature event at {seq[:i]!r}")
            self.assertEqual(rest, seq[:i], f"incomplete prefix discarded at {seq[:i]!r}")
            ev2, rest2 = mod.parse_input(rest + seq[i:])
            self.assertEqual(ev2, [("mouse", 35, 12, 1, "M")], f"split at {i}")
            self.assertEqual(rest2, "")

    def test_parse_input_focus_events_and_mixed_stream(self):
        mod = load_script()
        self.assertEqual(mod.parse_input("\x1b[I"), ([("focus", True)], ""))
        self.assertEqual(mod.parse_input("\x1b[O"), ([("focus", False)], ""))
        for i in (1, 2):  # split focus
            self.assertEqual(mod.parse_input("\x1b[I"[:i]), ([], "\x1b[I"[:i]))
        ev, rest = mod.parse_input("\x1b[I\x1b[<0;5;4M\x1b[<0;5;4m\x1b[O\x1b[<0;5")
        self.assertEqual(ev, [("focus", True), ("mouse", 0, 5, 4, "M"), ("mouse", 0, 5, 4, "m"), ("focus", False)])
        self.assertEqual(rest, "\x1b[<0;5")

    def test_parse_input_drops_real_garbage(self):
        mod = load_script()
        self.assertEqual(mod.parse_input("abc"), ([], ""))
        self.assertEqual(mod.parse_input("\x1bx\x1b[<0;5;4M"), ([("mouse", 0, 5, 4, "M")], ""))
        self.assertEqual(mod.parse_input("\x1b[Z"), ([], ""))
        self.assertEqual(mod.parse_input("\x1b[<" + "9" * 40), ([], ""))  # absurd prefix does not get stuck


class WheelSwitch(unittest.TestCase):
    """Item 6: the wheel switches window without touching the active pane of the window left behind."""

    def setUp(self):
        # no attached client: there are no focus events, which would make the sidebar give the focus back by itself and hide what the test measures
        self.srv = Server(hooks=False, attached=False)
        self.addCleanup(self.srv.close)
        srv = self.srv
        srv.t("new-window", "-d", "-t", "t:2", "sleep 100000")
        srv.t("split-window", "-d", "-h", "-t", "t:1", "sleep 100000")  # window 1: two real panes
        srv.sb("sync")
        self.sbs = srv.wait_ready(2)
        self.reals = srv.t("list-panes", "-t", "t:1", "-F", f"#{{pane_id}}{SEP}#{{@sidebar}}").splitlines()
        self.reals = [l.split(SEP)[0] for l in self.reals if l.endswith(SEP)]
        self.assertEqual(len(self.reals), 2, self.reals)
        # as after clicking the sidebar and the focus going back: the "previous" pane of window 1 is the sidebar
        srv.t("select-window", "-t", "t:1")
        srv.t("select-pane", "-t", self.sbs[1])
        srv.t("select-pane", "-t", self.reals[0])

    def test_wheel_does_not_change_active_pane_of_the_window_left(self):
        srv = self.srv
        self.assertEqual(srv.t("display", "-p", "-t", "t:1", "#{pane_id}"), self.reals[0])
        send(srv, self.sbs[1], "\x1b[<65;5;3M")  # scrolls down on the sidebar of window 1
        self.assertTrue(wait_until(lambda: srv.t("display", "-p", "-t", "t:", "#{window_index}") == "2"),
                        "the wheel did not switch to window 2")
        time.sleep(0.3)  # deliberate wait: gives a late select-pane time to act (there is no event to wait for)
        self.assertEqual(srv.t("display", "-p", "-t", "t:1", "#{pane_id}"), self.reals[0],
                         f"the wheel changed the active pane of window 1 (its sidebar: {self.sbs[1]})")

    def test_wheel_hands_focus_back_when_the_sidebar_itself_was_active(self):
        srv = self.srv
        srv.t("select-pane", "-t", self.sbs[1])  # the focus stayed on the sidebar (last pane: the real one)
        send(srv, self.sbs[1], "\x1b[<65;5;3M")
        self.assertTrue(wait_until(lambda: srv.t("display", "-p", "-t", "t:", "#{window_index}") == "2"))
        self.assertTrue(wait_until(lambda: srv.t("display", "-p", "-t", "t:1", "#{pane_id}") == self.reals[0]),
                        "the focus did not go back to the real pane of window 1")


class WheelThrottle(Base):
    """The burst of wheel events of one gesture (touchpad) switches one tab, not one per event."""

    def window(self):
        return self.srv.t("display", "-p", "-t", "t:", "#{window_index}")

    def test_burst_of_wheel_events_switches_one_tab(self):
        # fewer events than windows: an unthrottled wheel cannot wrap back to window 2
        send(self.srv, self.sbs[1], "\x1b[<65;5;3M" * 3)
        self.assertTrue(wait_until(lambda: self.window() != "1"), "the wheel did not switch tabs")
        time.sleep(0.3)  # deliberate wait: gives extra switches time to show up (there is no event to wait for)
        self.assertEqual(self.window(), "2", "the burst switched more than one tab")

    def test_wheel_events_spaced_apart_each_switch_a_tab(self):
        send(self.srv, self.sbs[1], "\x1b[<65;5;3M")
        self.assertTrue(wait_until(lambda: self.window() == "2"))
        time.sleep(0.3)  # past WHEEL_GAP: the next event is another gesture
        send(self.srv, self.sbs[1], "\x1b[<65;5;3M")
        self.assertTrue(wait_until(lambda: self.window() == "3"), "the second gesture did not switch tabs")


class NewTabClick(unittest.TestCase):
    """Item 8b: the click on "+ new tab" creates the window, but outside the loop process (new() waits up to 0.6 s)."""

    def test_click_creates_window_with_sidebar_via_detached_child(self):
        srv = Server(hooks=False, shim=True)
        self.addCleanup(srv.close)
        srv.add_windows(2)
        srv.sb("sync")
        sbs = srv.wait_ready(2)
        srv.t("select-window", "-t", "t:1")
        mouse(srv, sbs[1], y=5)  # "+ new tab" row
        self.assertTrue(wait_until(lambda: len(srv.sidebars()) == 3 and srv.t("display", "-p", "-t", "t:3", "#{pane_id}"),
                                   timeout=4.0), f"new window without a sidebar: {srv.sidebars()}")
        loop_pid = srv.t("display", "-p", "-t", sbs[1], "#{pane_pid}")
        made = [c for c in srv.calls() if c[2].startswith("new-window")]
        self.assertEqual(len(made), 1, made)
        # observable without a clock: the caller of new-window was not the sidebar's loop process
        self.assertNotEqual(made[0][0], loop_pid, "new() ran inside the loop process (blocks clicks for up to 0.6 s)")
        # and the loop did not get stuck: the sidebar of window 1 keeps responding
        hover(srv, sbs[1], y=2)
        self.assertTrue(wait_until(lambda: "×" in srv.capture(sbs[1]), timeout=2.0))


class EmptyAreaDoubleClick(unittest.TestCase):
    """Double click on the sidebar's empty area (blank row or below the list) opens a tab, through the detached process."""

    def setUp(self):
        self.srv = Server(hooks=False, shim=True)
        self.addCleanup(self.srv.close)
        self.srv.add_windows(2)
        self.srv.sb("sync")
        self.sbs = self.srv.wait_ready(2)
        self.srv.t("select-window", "-t", "t:1")

    def made(self):
        return [c for c in self.srv.calls() if c[2].startswith("new-window")]

    def test_double_click_on_blank_area_creates_window_single_click_does_not(self):
        srv = self.srv
        press = "\x1b[<0;5;{y}M\x1b[<0;5;{y}m"
        send(srv, self.sbs[1], press.format(y=4))  # blank row (a single click)
        hover(srv, self.sbs[1], y=2)  # events arrive in order: once the hover x shows, the earlier click has already been handled
        self.assertTrue(wait_until(lambda: "×" in srv.capture(self.sbs[1]), timeout=2.0))
        self.assertEqual(self.made(), [], "a single click opened a tab")
        send(srv, self.sbs[1], press.format(y=9) * 2)  # below the list, two clicks in a row
        self.assertTrue(wait_until(lambda: len(srv.sidebars()) == 3 and srv.t("display", "-p", "-t", "t:3", "#{pane_id}"),
                                   timeout=4.0), f"the double click did not create the tab: {srv.sidebars()}")
        made = self.made()
        self.assertEqual(len(made), 1, made)
        loop_pid = srv.t("display", "-p", "-t", self.sbs[1], "#{pane_pid}")
        self.assertNotEqual(made[0][0], loop_pid, "new() ran inside the loop process (blocks clicks)")

    def test_blank_then_tab_then_blank_is_not_a_double_click(self):
        srv = self.srv
        press = "\x1b[<0;5;{y}M\x1b[<0;5;{y}m"
        # blank, row of tab 1 (already active: no window change), blank: all well within 0.4 s
        send(srv, self.sbs[1], press.format(y=4) + press.format(y=2) + press.format(y=4))
        hover(srv, self.sbs[1], y=2)  # events arrive in order: once the hover x shows, the earlier clicks have already been handled
        self.assertTrue(wait_until(lambda: "×" in srv.capture(self.sbs[1]), timeout=2.0))
        time.sleep(1.0)  # deliberate wait: `new` goes out in a detached process, so the wrong window takes a while to show up
        self.assertEqual(self.made(), [], "a click on a tab in between did not break the double click")

    def test_two_slow_clicks_do_not_count_as_double(self):
        srv = self.srv
        press = "\x1b[<0;5;4M\x1b[<0;5;4m"
        send(srv, self.sbs[1], press)
        time.sleep(0.6)  # deliberate wait: the double click window is 0.4 s
        send(srv, self.sbs[1], press)
        hover(srv, self.sbs[1], y=2)
        self.assertTrue(wait_until(lambda: "×" in srv.capture(self.sbs[1]), timeout=2.0))
        self.assertEqual(self.made(), [], "two slow clicks opened a tab")


if __name__ == "__main__":
    unittest.main()
