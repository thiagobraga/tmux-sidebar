import fcntl
import os
import signal
import subprocess
import sys
import time

from sidebar.core import SEP, is_sidebar, is_visible, opt, runtime_path, tmux


CHILDREN = []  # detached `new` processes started by the click on "+ new tab"


def sidebar_panes():
    out = tmux("list-panes", "-a", "-F", f"#{{pane_id}}{SEP}#{{window_id}}{SEP}#{{@sidebar}}{SEP}#{{pane_start_command}}")
    res = []
    for line in out.splitlines():
        pid, wid, flag, start = (line.split(SEP) + ["", "", "", ""])[:4]
        if is_sidebar(flag, start):
            res.append((pid, wid))
    return res


def lock_sync():
    # O_NOFOLLOW and no truncation: a symlink planted in place of the lock is not followed and its target is not wiped.
    # If it cannot be opened, sync goes on without a lock (a sidebar duplicated by a race is closed by the next sync)
    try:
        fd = os.open(runtime_path(f"tmux-sidebar-{os.getuid()}.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return None
    lock = os.fdopen(fd, "r+")  # the lock holds while the object is alive (until the end of sync)
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def sync():
    lock = lock_sync()
    enabled = opt("@sidebar-enabled", "on") == "on"
    have = {}
    for pid, wid in sidebar_panes():
        have.setdefault(wid, []).append(pid)
    if not enabled:
        for pids in have.values():
            for pid in pids:
                tmux("kill-pane", "-t", pid)
        return
    side = opt("@sidebar-side", "left")
    width = opt("@sidebar-width", "26")
    me = os.path.realpath(sys.argv[0])
    for pids in have.values():
        for extra in pids[1:]:
            tmux("kill-pane", "-t", extra)
    for wid in tmux("list-windows", "-a", "-F", "#{window_id}").splitlines():
        if wid in have:
            continue
        flags = ["-f", "-h", "-d", "-l", width, "-P", "-F", "#{pane_id}"]
        if side == "left":
            flags.insert(2, "-b")
        pid = tmux("split-window", *flags, "-t", wid, f"exec {me} run")
        if pid:
            tmux("set", "-p", "-t", pid, "@sidebar", "1")
            tmux("select-pane", "-t", pid, "-T", "sidebar")


def prune():
    # panes restored by resurrect: titled "sidebar" but not a real sidebar (they became a shell); the real sidebar stays
    out = tmux("list-panes", "-a", "-F", f"#{{pane_id}}{SEP}#{{pane_title}}{SEP}#{{@sidebar}}{SEP}#{{pane_start_command}}")
    for line in out.splitlines():
        pid, title, flag, start = (line.split(SEP) + ["", "", "", ""])[:4]
        if title == "sidebar" and not is_sidebar(flag, start):
            tmux("kill-pane", "-t", pid)
    sync()


def new(path=None):
    # the sidebar is born first and the shell is born already at its final width: nothing is resized
    side = opt("@sidebar-side", "left")
    width = int(opt("@sidebar-width", "26"))
    path = path or tmux("display", "-p", "#{pane_current_path}")
    me = os.path.realpath(sys.argv[0])
    target = os.environ.get("TMUX_PANE", "")
    where = ["-t", tmux("display", "-p", "-t", target, "#{session_id}") + ":"] if target else []
    if opt("@sidebar-enabled", "on") != "on":
        # sidebar turned off: normal window in the directory, already selected
        tmux("new-window", *where, "-c", path)
        return
    out = tmux("new-window", "-d", *where, "-P", "-F", f"#{{pane_id}}{SEP}#{{window_width}}{SEP}#{{window_id}}",
               "-c", path, f"exec {me} run")
    sb, ww, wid = out.split(SEP)
    tmux("set", "-p", "-t", sb, "@sidebar", "1")
    tmux("select-pane", "-t", sb, "-T", "sidebar")
    flags = ["-h", "-l", str(int(ww) - width - 1), "-c", path, "-t", sb]
    if side != "left":
        flags.insert(1, "-b")
    tmux("split-window", *flags)
    # waits for the sidebar to draw its first frame (up to 0.6 s) before showing the window
    for _ in range(60):
        if tmux("display", "-p", "-t", sb, "#{@sidebar-ready}") == "1":
            break
        time.sleep(0.01)
    # only shows the window once it is ready (sidebar + shell in place): no intermediate frame
    tmux("select-window", "-t", wid)


def reap_children():
    CHILDREN[:] = [c for c in CHILDREN if c.poll() is None]  # reaps the ones that already finished (no zombies)


def new_detached(path):
    # new() waits up to 0.6 s for the new sidebar: runs in its own process so it does not block the loop's clicks
    # (the environment goes along: TMUX_PANE makes new() create the window in the same session)
    reap_children()
    CHILDREN.append(subprocess.Popen([os.path.realpath(sys.argv[0]), "new", path], start_new_session=True,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))


def wake():
    # SIGWINCH only to the visible sidebars: the hidden ones check their own visibility by themselves
    out = tmux("list-panes", "-a", "-F", f"#{{pane_pid}}{SEP}#{{window_active}}{SEP}#{{session_attached}}{SEP}#{{@sidebar}}{SEP}#{{pane_start_command}}")
    for line in out.splitlines():
        pid, active, attached, flag, start = (line.split(SEP) + ["", "", "", "", ""])[:5]
        if is_visible(active, attached) and is_sidebar(flag, start):
            try:
                os.kill(int(pid), signal.SIGWINCH)
            except (ValueError, OSError):
                pass


def refresh_hidden(session):
    # tmux shows the frame kept by a hidden sidebar as soon as its window comes back: redraws them after the tab list changes
    out = tmux("list-panes", "-s", "-t", session, "-F",
               SEP.join(["#{pane_pid}", "#{window_active}", "#{@sidebar}", "#{pane_start_command}"]))
    for line in out.splitlines():
        pid, active, flag, start = (line.split(SEP) + ["", "", ""])[:4]
        if active != "1" and is_sidebar(flag, start):
            try:
                os.kill(int(pid), signal.SIGWINCH)
            except (ValueError, OSError):
                pass


def nav(direction, pane=None):
    # walks through the real panes of all tabs of the session, in order (panes of the window, then the next tab), wrapping around at the ends
    where = ["-t", pane] if pane else []
    session = tmux("display", "-p", *where, "#{session_id}")
    out = tmux("list-panes", "-s", "-t", session, "-F",
               SEP.join(["#{window_id}", "#{window_active}", "#{pane_id}", "#{pane_active}", "#{@sidebar}", "#{pane_start_command}"]))
    flat, cur = [], None
    for line in out.splitlines():
        f = line.split(SEP)
        if len(f) < 6 or is_sidebar(f[4], f[5]):
            continue
        if cur is None and f[1] == "1":
            cur = len(flat)  # no real active pane (sidebar active): starts at the first pane of the active tab
        if f[1] == "1" and f[3] == "1":
            cur = len(flat)
        flat.append((f[0], f[2]))
    if not flat or cur is None:
        return
    wid, pid = flat[(cur + (1 if direction == "next" else -1)) % len(flat)]
    tmux("select-window", "-t", wid, ";", "select-pane", "-t", pid)


def toggle():
    now = opt("@sidebar-enabled", "on")
    tmux("set", "-g", "@sidebar-enabled", "off" if now == "on" else "on")
    sync()
