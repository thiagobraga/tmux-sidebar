#!/usr/bin/env python3
"""Reproduces two sidebar bugs in an isolated tmux (does not touch your tmux).

1. Stale frame when switching tabs.
   The sidebar of a hidden window keeps the last frame it drew:
   the one from the click that left it (the target tab highlighted, with the hover x).
   When going back to that window, tmux shows that frame until the sidebar
   process wakes up and redraws.
2. @sidebar race.
   sync/new create the sidebar pane and only then set @sidebar=1.
   In the meantime list-panes shows the sidebar as an ordinary pane,
   and render draws one extra row in the list.

Exits with 1 if any bug shows up, 0 if nothing shows up (works as a regression test).

Usage: tests/reproduce.py [--script PATH] [--trials N] [--windows N] [--creations N]
"""
import argparse
import os
import random
import statistics
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import HERE, Server, stale_trial  # noqa: E402


def repro_stale(script, windows, trials, hooks):
    srv = Server(script, hooks)
    try:
        srv.add_windows(windows)
        srv.sb("sync")
        sbs = srv.wait_ready(windows)
        cur = 1
        srv.t("select-window", "-t", "t:1")
        time.sleep(1.2)
        res = []
        for _ in range(trials):
            target = random.choice([w for w in sbs if w != cur])
            res.append(stale_trial(srv, sbs, cur, target))
            cur = target
            # wait out of phase with the 1 s timeout of the sidebars' select
            time.sleep(random.uniform(1.1, 2.0))
        return res
    finally:
        srv.close()


def repro_race(script, creations):
    srv = Server(script, hooks=False)
    seen, stop = set(), threading.Event()

    def watch():
        # what the sidebar would draw: any script pane listed as a tab (snapshot) is a bug
        while not stop.is_set():
            for w in mod.snapshot("t"):
                seen.update(p["id"] for p in w["panes"])

    th = threading.Thread(target=watch, daemon=True)
    try:
        mod = srv.load_module()
        th.start()
        made = {"sync": set(), "new": set()}
        for _ in range(creations):
            before = srv.script_panes()
            srv.t("new-window", "-d", "-t", "t:", "sleep 100000")
            srv.sb("sync")
            made["sync"] |= srv.script_panes() - before
            before = srv.script_panes()
            srv.sb("new", "/tmp")
            made["new"] |= srv.script_panes() - before
        time.sleep(0.2)
        stop.set()
        th.join()
        return {k: (len(v & seen), len(v)) for k, v in made.items()}
    finally:
        stop.set()
        srv.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--script", default=os.path.join(HERE, "..", "tmux-sidebar"))
    ap.add_argument("--trials", type=int, default=10)
    ap.add_argument("--windows", type=int, default=8)
    ap.add_argument("--creations", type=int, default=15)
    a = ap.parse_args()
    script = os.path.realpath(a.script)
    bug = False

    print(f"script: {script}")
    for hooks in (False, True, "wake"):
        label = {False: "without hooks (only the 1 s timeout)", True: "with the SIGWINCH hooks from tmux.conf (pkill)",
                 "wake": "with the `tmux-sidebar wake` hooks"}[hooks]
        res = repro_stale(script, a.windows, a.trials, hooks)
        bad = [r for r in res if r["wrong"]]
        ms = [r["ms"] for r in bad if r["ms"] is not None]
        print(f"\n[1] stale frame when switching tabs, {label}")
        print(f"    {len(bad)} of {len(res)} switches showed the wrong tab highlighted")
        if ms:
            print(f"    time on screen: median {statistics.median(ms):.0f} ms, max {max(ms):.0f} ms")
        if any(r["ms"] is None for r in bad):
            print("    some switch did not correct itself within 1.5 s")
        if bad:
            ex = next((r for r in bad if "×" in r["wrong"]), bad[0])
            print(f"    example of the stale frame: {ex['wrong']!r}")
        bug |= bool(bad)

    print("\n[2] @sidebar race (new sidebar listed as a tab by the sidebar's snapshot)")
    for how, (hit, total) in repro_race(script, a.creations).items():
        print(f"    {how}: {hit} of {total} new sidebars showed up as a tab in the snapshot")
        bug |= hit > 0

    print("\nRESULT:", "bug reproduced" if bug else "no bug showed up")
    sys.exit(1 if bug else 0)


if __name__ == "__main__":
    main()
