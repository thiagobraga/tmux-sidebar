import os
import re
import time
import unicodedata

from sidebar.core import SEP, is_sidebar, is_visible, tmux


EMPTY_SINCE = {}


HOVER = [None]  # index of the row under the mouse (shows the close "x")


def width_of(s):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def clip(s, n):
    out, w = "", 0
    for c in s:
        cw = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if w + cw > n:
            break
        out += c
        w += cw
    return out + " " * (n - w)


def clean_title(title, cmd):
    t = re.sub(r"^[⠀-⣿✳✱✻✽✶·*\s]+", "", title or "").strip()
    if not t or t in ("sidebar",):
        return cmd
    return t


def agent_icon(cmd, title):
    c = cmd.lower()
    t = title or ""
    if "opencode" in c:
        return "◆", True
    if "codex" in c:
        return "◎", True
    if "claude" in c or re.match(r"^[⠀-⣿✳✱✻✽✶]", t):
        return "✳", True
    return "$", False


def snapshot(session, me=None, geo=None):
    fmt = SEP.join([
        "#{window_id}", "#{window_index}", "#{window_active}", "#{window_bell_flag}",
        "#{window_activity_flag}", "#{pane_id}", "#{pane_active}", "#{pane_title}",
        "#{pane_current_command}", "#{@sidebar}", "#{pane_current_path}", "#{host}",
        "#{pane_width}", "#{pane_height}", "#{@sidebar-width}", "#{pane_start_command}",
        "#{session_attached}", "#{window_width}",
    ])
    wins = {}
    order = []
    for line in tmux("list-panes", "-s", "-t", session, "-F", fmt).splitlines():
        f = line.split(SEP)
        if len(f) < 18:
            continue
        wid, idx, wact, bell, act, pid, pact, title, cmd, sb, path, host, pw, ph, want, start, attached, ww = f[:18]
        if pid == me and geo is not None:
            geo.update(w=int(pw), h=int(ph), want=want or "26", visible=is_visible(wact, attached), ww=ww)
        if wid not in wins:
            wins[wid] = dict(id=wid, idx=idx, active=wact == "1", bell=bell == "1", panes=[], sidebars=0, own=False)
            order.append(wid)
        if pid == me:
            wins[wid]["own"] = True
        if is_sidebar(sb, start):
            wins[wid]["sidebars"] += 1
            continue
        wins[wid]["panes"].append(dict(id=pid, active=pact == "1", title=title, cmd=cmd, path=path, host=host))
    return [wins[w] for w in order]


def render(session, rows_out, width, me=None, geo=None):
    wins = snapshot(session, me, geo)
    # window with only the sidebar: closes it
    now = time.time()
    for w in wins:
        if not w["panes"] and w["sidebars"]:
            first = EMPTY_SINCE.setdefault(w["id"], now)
            if now - first > 0.25:
                tmux("kill-window", "-t", w["id"])
        else:
            EMPTY_SINCE.pop(w["id"], None)
    wins = [w for w in wins if w["panes"]]
    dim, rst, bold = "\x1b[2m", "\x1b[0m", "\x1b[1m"
    green, orange, rev = "\x1b[32m", "\x1b[33m", "\x1b[7m"
    nw = max([len(w["idx"]) for w in wins] + [1])
    lines = []
    listed = []  # the list without highlight and hover: the same in every sidebar of the session
    rows_out.clear()
    for w in wins:
        n = len(w["panes"])
        # each sidebar highlights its OWN window: it only shows up with the window active, so the frame kept while hidden stays correct
        here = w["own"] if me else w["active"]
        for i, p in enumerate(w["panes"]):
            icon, agent = agent_icon(p["cmd"], p["title"])
            title = clean_title(p["title"], p["cmd"])
            if title in (p["host"], p["cmd"], "zsh", "bash"):
                title = os.path.basename(p["path"].rstrip("/")) or "/"
            braille = bool(re.match(r"^[⠀-⣿]", p["title"] or ""))
            color = green if braille else (orange if (w["bell"] and not here) else "")
            if n == 1:
                num, conn = w["idx"], " "
            else:
                num = w["idx"] if i == 0 else " "
                conn = "┌" if i == 0 else ("└" if i == n - 1 else "├")
            listed.append((w["id"], p["id"], num, conn, icon, title))
            sel = here and p["active"]
            hov = HOVER[0] == len(lines)
            red = "\x1b[31m"
            if sel:
                if hov:
                    line = f"{rev}{bold}{clip(f'{num:>{nw}}{conn} {icon} {title}', width - 3)} × {rst}"
                else:
                    line = f"{rev}{bold}{clip(f'{num:>{nw}}{conn} {icon} {title}', width - 1)} {rst}"
            else:
                pre = f"{num:>{nw}}{conn} "
                if hov:
                    line = f"{dim}{pre}{rst}{color}{icon}{rst} {clip(title, width - 3 - len(pre) - 2)} {red}×{rst} "
                else:
                    line = f"{dim}{pre}{rst}{color}{icon}{rst} {clip(title, width - 1 - len(pre) - 2)} "
            lines.append(line)
            rows_out.append(("pane", (w["id"], p["id"], n)))
    if geo:  # empty: `me` is not in this session (the draw loop relies on it)
        geo["list"] = tuple(listed)
    lines.append("")
    lines.append(f"{dim} + new tab{rst}")
    rows_out.append(None)
    rows_out.append(("new", None))
    return lines
