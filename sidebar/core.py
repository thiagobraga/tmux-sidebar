import os
import subprocess
import tempfile


SEP = "\x1f"


def tmux(*args):
    r = subprocess.run(["tmux", *args], capture_output=True, text=True)
    return r.stdout.rstrip("\n")


def opt(name, default):
    v = tmux("show", "-gv", name)
    return v or default


def is_sidebar(flag, start):
    # same criterion in sync and in snapshot: @sidebar mark OR start command (the mark is only set after the pane is created)
    return flag == "1" or "tmux-sidebar run" in start


def is_visible(active, attached):
    # visible = active window of the session AND session with an attached client (window_active of a detached session stays 1)
    return active == "1" and attached.isdigit() and int(attached) > 0


def runtime_path(name):
    # $XDG_RUNTIME_DIR (private to the user) first, if the folder exists; without it, the temp folder
    base = os.environ.get("XDG_RUNTIME_DIR")
    return os.path.join(base if base and os.path.isdir(base) else tempfile.gettempdir(), name)
