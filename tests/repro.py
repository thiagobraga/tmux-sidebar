#!/usr/bin/env python3
"""Reproduz dois bugs da sidebar num tmux isolado (nao toca no seu tmux).

1. Frame velho ao trocar de aba.
   A sidebar de uma janela escondida guarda o ultimo frame que desenhou:
   o do clique que saiu dela (a aba de destino destacada, com o x do hover).
   Ao voltar para essa janela, o tmux mostra esse frame ate o processo
   da sidebar acordar e redesenhar.
2. Corrida do @sidebar.
   sync/new criam o pane da sidebar e so depois marcam @sidebar=1.
   Nesse meio-tempo o list-panes mostra a sidebar como um pane comum,
   e o render desenha uma linha a mais na lista.

Sai com 1 se algum bug aparecer, 0 se nada aparecer (serve de teste de regressao).

Uso: tests/repro.py [--script CAMINHO] [--trials N] [--windows N] [--creations N]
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
            # espera fora de fase com o timeout de 1 s do select das sidebars
            time.sleep(random.uniform(1.1, 2.0))
        return res
    finally:
        srv.close()


def repro_race(script, creations):
    srv = Server(script, hooks=False)
    seen, stop = set(), threading.Event()

    def watch():
        # o que a sidebar desenharia: qualquer pane do script listado como aba (snapshot) e bug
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
        label = {False: "sem hooks (so o timeout de 1 s)", True: "com os hooks de SIGWINCH do tmux.conf (pkill)",
                 "wake": "com os hooks `tmux-sidebar wake`"}[hooks]
        res = repro_stale(script, a.windows, a.trials, hooks)
        bad = [r for r in res if r["wrong"]]
        ms = [r["ms"] for r in bad if r["ms"] is not None]
        print(f"\n[1] frame velho ao trocar de aba, {label}")
        print(f"    {len(bad)} de {len(res)} trocas mostraram a aba errada destacada")
        if ms:
            print(f"    tempo na tela: mediana {statistics.median(ms):.0f} ms, max {max(ms):.0f} ms")
        if any(r["ms"] is None for r in bad):
            print("    alguma troca nao corrigiu em 1,5 s")
        if bad:
            ex = next((r for r in bad if "×" in r["wrong"]), bad[0])
            print(f"    exemplo do frame velho: {ex['wrong']!r}")
        bug |= bool(bad)

    print("\n[2] corrida do @sidebar (sidebar nova listada como aba pelo snapshot da sidebar)")
    for how, (hit, total) in repro_race(script, a.creations).items():
        print(f"    {how}: {hit} de {total} sidebars novas apareceram como aba no snapshot")
        bug |= hit > 0

    print("\nRESULTADO:", "bug reproduzido" if bug else "nenhum bug apareceu")
    sys.exit(1 if bug else 0)


if __name__ == "__main__":
    main()
