#!/usr/bin/env python3
"""Testes de regressao da sidebar, sempre num tmux isolado (ver harness.py).

Uso: python3 -m unittest discover -s tests -v
"""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import SGR, Server, hover, highlighted, mouse, stale_trial, wait_until  # noqa: E402


class Base(unittest.TestCase):
    windows = 4

    def setUp(self):
        self.srv = Server(hooks=False)
        self.addCleanup(self.srv.close)
        self.srv.add_windows(self.windows)
        self.srv.sb("sync")
        self.sbs = self.srv.wait_ready(self.windows)
        self.srv.t("select-window", "-t", "t:1")


class StaleFrame(Base):
    """Item 1: o frame guardado na sidebar escondida tem que estar certo quando a janela volta."""

    def test_destination_sidebar_shows_own_tab_highlighted_right_after_switch(self):
        cur = 1
        for target in (3, 2, 4, 1):
            r = stale_trial(self.srv, self.sbs, cur, target)
            self.assertTrue(r["switched"], f"clique {cur}->{target} nao trocou de janela")
            self.assertIsNone(r["wrong"], f"clique {cur}->{target}: frame velho na sidebar nova: {r['wrong']!r}")
            cur = target

    def test_hidden_sidebar_frame_highlights_own_window_and_has_no_hover_mark(self):
        mouse(self.srv, self.sbs[1], y=4)  # clica na aba 3 pela sidebar da janela 1
        self.assertTrue(wait_until(lambda: self.srv.t("display", "-p", "-t", "t:", "#{window_index}") == "3"))

        def settled():
            cap = self.srv.capture(self.sbs[1])
            return cap if "×" not in cap else None
        cap = wait_until(settled, timeout=3.0)
        self.assertTrue(cap, f"frame escondido da janela 1 ainda tem o x do hover:\n{self.srv.capture(self.sbs[1])}")
        idx, text = highlighted(cap)
        self.assertEqual(idx, 1, f"frame escondido da janela 1 destaca {text!r}, nao a propria aba")

    def test_render_highlights_the_window_of_the_sidebar_not_the_active_one(self):
        mod = self.srv.load_module()
        rows = []
        lines = mod.render("t", rows, 26, self.sbs[3], {})  # janela ativa e a 1; a sidebar e a da 3
        marked = [SGR.sub("", ln).strip() for ln in lines if "\x1b[7m" in ln]
        self.assertEqual(len(marked), 1, marked)
        self.assertTrue(marked[0].startswith("3"), f"destacou {marked[0]!r}")


class SidebarRace(unittest.TestCase):
    """Item 2: durante a criacao a sidebar nunca pode aparecer como aba na lista renderizada."""

    def test_pane_started_by_the_script_without_flag_is_not_a_tab(self):
        # deterministico: reproduz o meio-tempo da corrida (pane da sidebar ja existe, @sidebar ainda nao)
        srv = Server(hooks=False)
        self.addCleanup(srv.close)
        mod = srv.load_module()
        fake = srv.t("split-window", "-d", "-h", "-P", "-F", "#{pane_id}", "-t", "t:1",
                     "sh -c 'sleep 100000 # tmux-sidebar run'")
        self.assertTrue(fake.startswith("%"), fake)
        self.assertEqual(srv.t("display", "-p", "-t", fake, "#{@sidebar}"), "", "o pane tem que estar sem a marca")
        wins = mod.snapshot("t")
        listed = [p["id"] for w in wins for p in w["panes"]]
        self.assertNotIn(fake, listed, "pane iniciado pelo script (sem @sidebar) listado como aba")
        rows = []
        mod.render("t", rows, 26)
        self.assertEqual(len([r for r in rows if r and r[0] == "pane"]), 1, rows)

    def run_creations(self, how, n=6):
        # teste de estresse: so falha se a corrida disparar (o caso deterministico esta acima)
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
        self.assertGreaterEqual(len(made), n, "sidebars nao foram criadas")
        self.assertEqual(made & listed, set(), f"sidebar listada como aba durante a criacao ({how})")

    def test_sync_never_lists_new_sidebar_as_tab(self):
        self.run_creations("sync")

    def test_new_never_lists_new_sidebar_as_tab(self):
        self.run_creations("new")


class ClickRows(Base):
    """Item 3: o clique age na aba mostrada na tela, nao na lista mais nova que nao foi desenhada.

    `@sidebar-width = abc` faz o draw() renderizar sem nunca escrever outro frame: e o jeito de simular
    "tela congelada enquanto a lista muda" (o mesmo estado do retorno antecipado por largura errada).
    """
    windows = 3

    def test_click_acts_on_row_shown_on_screen(self):
        srv = self.srv
        ids = {i: srv.t("display", "-p", "-t", f"t:{i}", "#{window_id}") for i in (1, 2, 3)}
        # largura invalida: o draw() renderiza mas nunca escreve outro frame (a tela fica congelada)
        srv.t("set", "-g", "@sidebar-width", "abc")
        # nova janela na frente: a lista nova desloca todas as linhas, a tela continua com a antiga
        srv.t("new-window", "-d", "-b", "-t", "t:1", "sleep 100000")
        # espera limitada, sem sinal observavel: com o frame congelado nada muda no tmux quando a sidebar
        # renderiza a lista nova. O loop da sidebar roda a cada 1 s, entao 2,5 s cobrem >= 2 ticks.
        time.sleep(2.5)
        screen = srv.capture(self.sbs[1]).splitlines()
        self.assertIn("aba 2", SGR.sub("", screen[2]), f"a tela deveria mostrar a lista antiga:\n{screen[:6]}")
        mouse(srv, self.sbs[1], y=3)  # clica na linha que a tela mostra como "aba 2"
        self.assertTrue(wait_until(lambda: srv.active_window_id() == ids[2], timeout=3.0),
                        f"clique agiu em outra aba: janela ativa {srv.active_window_id()}, esperada {ids[2]} (aba 2)")


class HoverIdle(Base):
    """Item 4: o x do hover some sozinho quando o mouse para de mandar eventos."""
    windows = 2

    def test_hover_mark_clears_after_idle(self):
        srv = self.srv
        hover(srv, self.sbs[1], y=2)
        self.assertTrue(wait_until(lambda: "×" in srv.capture(self.sbs[1]), timeout=2.0), "hover nao mostrou o x")
        t0 = time.time()
        time.sleep(0.8)  # espera deliberada: a propria assercao abaixo e "ainda aparece 0,8 s depois do ultimo evento"
        self.assertIn("×", srv.capture(self.sbs[1]), "x sumiu cedo demais")
        gone = wait_until(lambda: "×" not in srv.capture(self.sbs[1]), timeout=5.0)
        self.assertTrue(gone, "x do hover ficou preso depois do mouse parar")
        self.assertLess(time.time() - t0, 4.5)


if __name__ == "__main__":
    unittest.main()
