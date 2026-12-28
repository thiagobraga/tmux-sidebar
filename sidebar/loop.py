import errno
import os
import re
import select
import signal
import sys
import termios
import time
import traceback
import tty

from sidebar.core import is_visible, runtime_path, tmux
from sidebar.ctl import new_detached, reap_children, refresh_hidden
from sidebar.render import HOVER, render


HIDDEN_PROBE = 5.0  # seconds between the visibility probes of a hidden sidebar (without `wake` hooks)
WHEEL_GAP = 0.15  # minimum seconds between two wheel tab switches (a touchpad sends several events per gesture)
LOG_MAX = 256 * 1024
EMPTY_CLICK = [0.0]  # time of the last click on an empty area (double click opens a tab)
MOUSE_RE = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])")
# prefix of a still incomplete sequence (the terminal read can split it in the middle)
PARTIAL_RE = re.compile(r"\x1b(\[(<\d*(;\d*(;\d*)?)?)?)?\Z")
LAST_ERROR = [None]


def parse_input(buf):
    """Terminal input -> (events, rest). The rest is an incomplete prefix, kept for the next read."""
    events = []
    while buf:
        m = MOUSE_RE.match(buf)
        if m:
            events.append(("mouse", int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)))
            buf = buf[m.end():]
        elif buf.startswith("\x1b[I"):
            events.append(("focus", True))
            buf = buf[3:]
        elif buf.startswith("\x1b[O"):
            events.append(("focus", False))
            buf = buf[3:]
        elif PARTIAL_RE.match(buf) and len(buf) <= 32:
            break
        else:
            buf = buf[1:]
    return events, buf


def log_error():
    # traceback in the log ($XDG_RUNTIME_DIR/tmux-sidebar.log); the same error repeated on every iteration does not fill the file
    tb = traceback.format_exc()
    if tb == LAST_ERROR[0]:
        return
    LAST_ERROR[0] = tb
    path = runtime_path("tmux-sidebar.log")
    try:
        # O_NOFOLLOW: a symlink planted in place of the log is not followed; any failure just gives up on logging
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            if os.fstat(fd).st_size > LOG_MAX:
                os.ftruncate(fd, 0)  # simple limit: past 256 KB, start over
            os.write(fd, f"{time.strftime('%F %T')} pane {os.environ.get('TMUX_PANE', '')}\n{tb}\n".encode("utf-8", "replace"))
        finally:
            os.close(fd)
    except OSError:
        pass


def run():
    me = os.environ.get("TMUX_PANE", "")
    session = tmux("display", "-p", "-t", me, "#{session_id}")
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setcbreak(fd)
    sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1003h\x1b[?1006h\x1b[?1004h")
    sys.stdout.flush()
    rows = []
    last = None
    listed = None  # tab list of the last draw
    width = 26
    hidden = False  # the window was hidden at the last draw
    probe_at = 0.0  # next visibility probe (only when hidden)
    asked = None  # (requested width, window width, pane width) of the last resize-pane
    last_mouse = time.time()
    last_wheel = 0.0
    # SIGWINCH (from tmux or from a hook) wakes the select through a pipe: immediate redraw, without fast polling
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    signal.set_wakeup_fd(wake_w)
    signal.signal(signal.SIGWINCH, lambda *_: None)
    def draw():
        nonlocal last, listed, width, hidden, probe_at, asked, session
        geo = {}
        # `rows` only changes after the early returns (wrong width, no geo): click/hover use the rows of the last frame computed for the screen
        fresh = []
        # a single tmux call per redraw
        lines = render(session, fresh, width, me, geo)
        if not geo:
            # the sidebar's window may have moved to another session (move-window, join-pane): finds its current session and draws that one
            now = tmux("display", "-p", "-t", me, "#{session_id}")
            if not now or now == session:
                return
            session = now
            lines = render(session, fresh, width, me, geo)
            if not geo:
                return
        if geo["w"] != width:
            width = geo["w"]
            lines = render(session, fresh, width, me, geo)
        if str(width) != geo["want"] and geo["visible"] and asked != (geo["want"], geo["ww"], width):
            # requests the width, but keeps drawing at the current one: in a narrow window tmux may not reach @sidebar-width
            # (only repeats the request if the requested width, the window's or the pane's changed: does not insist on every draw)
            asked = (geo["want"], geo["ww"], width)
            tmux("resize-pane", "-t", me, "-x", geo["want"])
        hidden = not geo["visible"]
        if hidden:
            probe_at = time.time() + HIDDEN_PROBE
        # draws even when hidden: the frame kept by tmux is always current
        rows[:] = fresh
        h = geo["h"]
        frame = "\x1b[H" + "".join(f"{ln}\x1b[K\r\n" for ln in lines[:h - 1]) + "\x1b[J"
        if frame != last:
            sys.stdout.write(frame)
            sys.stdout.flush()
            last = frame
        if geo["list"] != listed:
            listed = geo["list"]
            # only the visible one asks: a hidden sidebar woken by this would wake the others back
            if not hidden:
                refresh_hidden(session)
    def bounce():
        # gives the focus back to the real pane of the window
        tmux("select-pane", "-t", me, "-l")
    try:
        draw()
        tmux("set", "-p", "-t", me, "@sidebar-ready", "1")
        buf = ""
        while True:
            # an error in a loop iteration goes to the log and the sidebar stays alive (the pane is born with exec: if the process dies, the sidebar is gone)
            try:
                r, _, _ = select.select([fd, wake_r], [], [], 1.0)
                reap_children()
                # tmux does not tell when the mouse leaves the sidebar: with no event for ~2 s, the hover x goes away
                if HOVER[0] is not None and fd not in r and time.time() - last_mouse > 2:
                    HOVER[0] = None
                if wake_r in r:
                    try:
                        os.read(wake_r, 4096)
                    except BlockingIOError:
                        pass
                    draw()
                if not r:
                    # hidden: no list-panes; from time to time (the `wake` hooks are the normal path) it only checks
                    # whether the window became active again and the session has a client again
                    if hidden:
                        if time.time() < probe_at:
                            continue
                        probe_at = time.time() + HIDDEN_PROBE
                        active, _, attached = tmux("display", "-p", "-t", me, "#{window_active} #{session_attached}").partition(" ")
                        if not is_visible(active, attached):
                            continue
                    draw()
                    continue
                if fd not in r:
                    continue
                data = os.read(fd, 4096)
                if not data:
                    break  # EOF: the terminal is gone
                buf += data.decode("utf-8", "ignore")
                events, buf = parse_input(buf)
                for ev in events:
                    if ev[0] == "mouse":
                        _, btn, _x, y, kind = ev
                        last_mouse = time.time()
                        if btn >= 32 and btn not in (64, 65):
                            # mouse movement: only redraws when the row under the cursor changes
                            row = rows[y - 1] if 0 < y <= len(rows) else None
                            hv = y - 1 if row and row[0] == "pane" else None
                            if hv != HOVER[0]:
                                HOVER[0] = hv
                                draw()
                            continue
                        if btn in (64, 65) and kind == "M":
                            if time.time() - last_wheel < WHEEL_GAP:
                                continue
                            last_wheel = time.time()
                            # only switches window (in the sidebar's session); the focus only goes back to the real pane if the sidebar itself was active
                            tmux("select-window", "-t", f"{session}:{'+' if btn == 65 else '-'}", ";",
                                 "if-shell", "-F", "-t", me, "#{pane_active}", f"select-pane -t {me} -l")
                        elif (kind == "M" and btn == 0) or (kind == "m" and btn in (0, 1)):
                            row = rows[y - 1] if 0 < y <= len(rows) else None
                            xhit = bool(row and row[0] == "pane" and _x >= width - 3 and HOVER[0] == y - 1)
                            if btn == 0 and xhit != (kind == "m"):
                                # click on the x: ignores the press, acts on the release
                                if kind == "M":
                                    draw()
                                    continue
                            if kind == "m" and btn == 0 and not xhit:
                                continue
                            if row is not None and kind == "M" and btn == 0:
                                EMPTY_CLICK[0] = 0.0  # click on a real row in between: the double click on an empty area starts over
                            if row and row[0] == "new" and btn == 0 and (y > 1 or _x >= width - 3):
                                new_detached(tmux("display", "-p", "-t", session, "#{pane_current_path}"))
                            elif row and row[0] == "pane":
                                wid, pid, npanes = row[1]
                                if btn == 1 or xhit:
                                    # acts on button RELEASE: closing on press changes the focus before the release and the terminal pastes the selection
                                    # last real pane: closes the window at once (otherwise only the sidebar is left)
                                    tmux("kill-window" if npanes == 1 else "kill-pane", "-t", wid if npanes == 1 else pid)
                                else:
                                    tmux("select-window", "-t", wid, ";", "select-pane", "-t", pid)
                            elif row is None and btn == 0 and kind == "M":
                                # double click on an empty area (blank row or below the list): new tab, through the detached process
                                t = time.time()
                                if t - EMPTY_CLICK[0] < 0.4:
                                    EMPTY_CLICK[0] = 0.0
                                    new_detached(tmux("display", "-p", "-t", session, "#{pane_current_path}"))
                                else:
                                    EMPTY_CLICK[0] = t
                        HOVER[0] = None
                        draw()
                        continue
                    if ev[1]:
                        bounce()
                        draw()
            except OSError as e:
                if e.errno in (errno.EBADF, errno.EIO):
                    break  # tty is gone: exit instead of spinning in the error handling
                log_error()
                time.sleep(1)
            except Exception:
                log_error()
                time.sleep(1)
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            sys.stdout.write("\x1b[?1004l\x1b[?1006l\x1b[?1003l\x1b[?1000l\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
        except (termios.error, OSError):
            pass  # tty is already gone: nothing to restore
