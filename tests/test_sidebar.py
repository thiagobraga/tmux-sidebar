#!/usr/bin/env python3
"""Testes de regressao da sidebar, sempre num tmux isolado (ver harness.py).

Uso: python3 -m unittest discover -s tests -v
"""
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import SGR, Server, hover, highlighted, load_script, mouse, send, stale_trial, wait_until  # noqa: E402


SEP_ = "\x1f"


class Base(unittest.TestCase):
    windows = 4
    shim = False

    def setUp(self):
        self.srv = Server(hooks=False, shim=self.shim)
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

    Tela congelada de verdade: a sidebar da janela 1 e movida para outra sessao. O `session` dela fica velho,
    o snapshot nao a encontra (geo vazio) e o draw() renderiza mas nunca escreve outro frame.
    """
    windows = 3

    def test_click_acts_on_row_shown_on_screen(self):
        srv = self.srv
        ids = {i: srv.t("display", "-p", "-t", f"t:{i}", "#{window_id}") for i in (1, 2, 3)}
        srv.t("new-session", "-d", "-s", "u", "-x", "140", "-y", "40", "sleep 100000")
        srv.t("join-pane", "-d", "-s", self.sbs[1], "-t", "u:1")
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


class SplitInput(unittest.TestCase):
    """Item 9: uma sequencia de mouse partida entre duas leituras nao pode perder o clique.

    So testes da funcao pura: um teste de integracao com `sleep` entre as metades nao prova que o processo
    leu em duas partes (o tmux pode juntar os bytes), entao ele nao existe. Cobrimos todos os pontos de corte.
    """

    def test_parse_input_keeps_incomplete_prefix_at_every_split(self):
        mod = load_script()
        seq = "\x1b[<35;12;1M"
        for i in range(1, len(seq)):
            ev1, rest = mod.parse_input(seq[:i])
            self.assertEqual(ev1, [], f"evento antes da hora em {seq[:i]!r}")
            self.assertEqual(rest, seq[:i], f"prefixo incompleto descartado em {seq[:i]!r}")
            ev2, rest2 = mod.parse_input(rest + seq[i:])
            self.assertEqual(ev2, [("mouse", 35, 12, 1, "M")], f"split em {i}")
            self.assertEqual(rest2, "")

    def test_parse_input_focus_events_and_mixed_stream(self):
        mod = load_script()
        self.assertEqual(mod.parse_input("\x1b[I"), ([("focus", True)], ""))
        self.assertEqual(mod.parse_input("\x1b[O"), ([("focus", False)], ""))
        for i in (1, 2):  # focus partido
            self.assertEqual(mod.parse_input("\x1b[I"[:i]), ([], "\x1b[I"[:i]))
        ev, rest = mod.parse_input("\x1b[I\x1b[<0;5;4M\x1b[<0;5;4m\x1b[O\x1b[<0;5")
        self.assertEqual(ev, [("focus", True), ("mouse", 0, 5, 4, "M"), ("mouse", 0, 5, 4, "m"), ("focus", False)])
        self.assertEqual(rest, "\x1b[<0;5")

    def test_parse_input_drops_real_garbage(self):
        mod = load_script()
        self.assertEqual(mod.parse_input("abc"), ([], ""))
        self.assertEqual(mod.parse_input("\x1bx\x1b[<0;5;4M"), ([("mouse", 0, 5, 4, "M")], ""))
        self.assertEqual(mod.parse_input("\x1b[Z"), ([], ""))
        self.assertEqual(mod.parse_input("\x1b[<" + "9" * 40), ([], ""))  # prefixo absurdo nao fica preso


class WheelSwitch(unittest.TestCase):
    """Item 6: a roda troca de janela sem mexer no pane ativo da janela que ficou para tras."""

    def setUp(self):
        # sem cliente anexado: nao ha eventos de foco, que fariam a sidebar devolver o foco sozinha e esconderiam o que o teste mede
        self.srv = Server(hooks=False, attached=False)
        self.addCleanup(self.srv.close)
        srv = self.srv
        srv.t("new-window", "-d", "-t", "t:2", "sleep 100000")
        srv.t("split-window", "-d", "-h", "-t", "t:1", "sleep 100000")  # janela 1: dois panes reais
        srv.sb("sync")
        self.sbs = srv.wait_ready(2)
        self.reals = srv.t("list-panes", "-t", "t:1", "-F", f"#{{pane_id}}{SEP_}#{{@sidebar}}").splitlines()
        self.reals = [l.split(SEP_)[0] for l in self.reals if l.endswith(SEP_)]
        self.assertEqual(len(self.reals), 2, self.reals)
        # como depois de clicar na sidebar e o foco voltar: o pane "anterior" da janela 1 e a sidebar
        srv.t("select-window", "-t", "t:1")
        srv.t("select-pane", "-t", self.sbs[1])
        srv.t("select-pane", "-t", self.reals[0])

    def test_wheel_does_not_change_active_pane_of_the_window_left(self):
        srv = self.srv
        self.assertEqual(srv.t("display", "-p", "-t", "t:1", "#{pane_id}"), self.reals[0])
        send(srv, self.sbs[1], "\x1b[<65;5;3M")  # roda para baixo na sidebar da janela 1
        self.assertTrue(wait_until(lambda: srv.t("display", "-p", "-t", "t:", "#{window_index}") == "2"),
                        "a roda nao trocou para a janela 2")
        time.sleep(0.3)  # espera deliberada: da tempo de um select-pane tardio agir (nao ha evento para esperar)
        self.assertEqual(srv.t("display", "-p", "-t", "t:1", "#{pane_id}"), self.reals[0],
                         f"a roda mudou o pane ativo da janela 1 (sidebar dela: {self.sbs[1]})")

    def test_wheel_hands_focus_back_when_the_sidebar_itself_was_active(self):
        srv = self.srv
        srv.t("select-pane", "-t", self.sbs[1])  # o foco ficou na sidebar (ultimo pane: o real)
        send(srv, self.sbs[1], "\x1b[<65;5;3M")
        self.assertTrue(wait_until(lambda: srv.t("display", "-p", "-t", "t:", "#{window_index}") == "2"))
        self.assertTrue(wait_until(lambda: srv.t("display", "-p", "-t", "t:1", "#{pane_id}") == self.reals[0]),
                        "o foco nao voltou ao pane real da janela 1")


class NarrowWindow(Base):
    """Item 7: se o tmux nao alcanca @sidebar-width (janela estreita) a sidebar continua desenhando."""
    windows = 1
    shim = True

    def test_resize_is_requested_once_not_on_every_draw(self):
        srv = self.srv
        srv.t("resize-window", "-t", "t:1", "-x", "24")
        srv.t("resize-pane", "-t", self.sbs[1], "-x", "20")

        def resizes(since=0):
            return [c for c in srv.calls()[since:] if c[1] == self.sbs[1] and c[2].startswith("resize-pane")]
        self.assertTrue(wait_until(resizes, timeout=3.0), "a sidebar nem tentou chegar na largura pedida")
        time.sleep(0.5)  # espera deliberada: deixa assentar o pedido e o redesenho que ele provoca
        start = len(srv.calls())
        for y in (2, 3, 2, 3):
            hover(srv, self.sbs[1], y=y)  # cada mudanca de linha redesenha
            time.sleep(0.05)
        time.sleep(2.5)  # espera deliberada: >= 2 ticks de 1 s sem evento
        self.assertEqual(len(resizes(start)), 0, f"resize-pane repetido sem a largura ou a janela mudarem: {resizes(start)}")

    def test_sidebar_keeps_drawing_when_it_cannot_reach_the_wanted_width(self):
        srv = self.srv
        srv.t("resize-window", "-t", "t:1", "-x", "24")  # 24 < 26 (largura pedida) + 1 + painel real
        srv.t("resize-pane", "-t", self.sbs[1], "-x", "20")  # a sidebar cabe, mas nao chega a 26
        self.assertTrue(wait_until(lambda: int(srv.t("display", "-p", "-t", self.sbs[1], "#{pane_width}")) < 26),
                        "a janela estreita nao encolheu a sidebar")
        real = [p for p in srv.t("list-panes", "-t", "t:1", "-F", "#{pane_id}").split() if p != self.sbs[1]][0]
        srv.t("select-pane", "-t", real, "-T", "titulo novo")
        w = srv.t("display", "-p", "-t", self.sbs[1], "#{pane_width}")
        self.assertTrue(wait_until(lambda: "titulo" in srv.capture(self.sbs[1]), timeout=3.0),
                        f"sidebar congelada na janela estreita ({w} colunas):\n{srv.capture(self.sbs[1])}")


class Survives(unittest.TestCase):
    """Item 8a: erro no laco nao derruba a sidebar (o pane nasce com exec: processo morto = sidebar sumida)."""

    def test_sidebar_survives_a_crash_in_the_loop_logs_it_and_recovers(self):
        srv = Server(hooks=False)
        self.addCleanup(srv.close)
        # crash real: o binario `tmux` some por instantes (ex.: upgrade do pacote) e o subprocess levanta FileNotFoundError
        bindir = os.path.join(srv.dir, "bin")
        os.mkdir(bindir)
        os.symlink(shutil.which("tmux"), os.path.join(bindir, "tmux"))
        os.symlink(os.path.realpath(sys.executable), os.path.join(bindir, "python3"))
        srv.set_path(bindir)  # so os panes deste servidor
        srv.add_windows(2)
        srv.sb("sync")
        sbs = srv.wait_ready(2)
        os.unlink(os.path.join(bindir, "tmux"))
        log = os.path.join(srv.dir, "tmux-sidebar.log")
        self.assertTrue(wait_until(lambda: os.path.exists(log), timeout=4.0),
                        f"nenhum erro no log; sidebars vivas: {srv.sidebars()}")
        with open(log) as f:
            self.assertIn("FileNotFoundError", f.read())
        time.sleep(1.5)  # espera deliberada: se o laco fosse morrer, ja teria morrido
        self.assertEqual(set(srv.sidebars()), {1, 2}, "uma sidebar morreu com o erro")
        # a causa some: a sidebar volta a desenhar sozinha
        os.symlink(shutil.which("tmux"), os.path.join(bindir, "tmux"))
        real = [p for p in srv.t("list-panes", "-t", "t:1", "-F", "#{pane_id}").split() if p != sbs[1]][0]
        srv.t("select-pane", "-t", real, "-T", "depois do erro")
        self.assertTrue(wait_until(lambda: "depois do erro" in srv.capture(sbs[1]), timeout=4.0),
                        f"sidebar nao voltou a desenhar:\n{srv.capture(sbs[1])}")


class NewTabClick(unittest.TestCase):
    """Item 8b: o clique em "+ nova aba" cria a janela, mas fora do processo do loop (o new() espera ate 0,6 s)."""

    def test_click_creates_window_with_sidebar_via_detached_child(self):
        srv = Server(hooks=False, shim=True)
        self.addCleanup(srv.close)
        srv.add_windows(2)
        srv.sb("sync")
        sbs = srv.wait_ready(2)
        srv.t("select-window", "-t", "t:1")
        mouse(srv, sbs[1], y=5)  # linha "+ nova aba"
        self.assertTrue(wait_until(lambda: len(srv.sidebars()) == 3 and srv.t("display", "-p", "-t", "t:3", "#{pane_id}"),
                                   timeout=4.0), f"janela nova sem sidebar: {srv.sidebars()}")
        loop_pid = srv.t("display", "-p", "-t", sbs[1], "#{pane_pid}")
        made = [c for c in srv.calls() if c[2].startswith("new-window")]
        self.assertEqual(len(made), 1, made)
        # observavel sem relogio: quem chamou o new-window nao foi o processo do laco da sidebar
        self.assertNotEqual(made[0][0], loop_pid, "o new() rodou dentro do processo do laco (bloqueia cliques ate 0,6 s)")
        # e o laco nao ficou preso: a sidebar da janela 1 segue respondendo
        hover(srv, sbs[1], y=2)
        self.assertTrue(wait_until(lambda: "×" in srv.capture(sbs[1]), timeout=2.0))


class HiddenSidebars(unittest.TestCase):
    """Item 4: sidebar escondida nao roda list-panes a toa; `wake` so acorda as visiveis."""

    def setUp(self):
        self.srv = Server(hooks=False, shim=True)
        self.addCleanup(self.srv.close)
        self.srv.add_windows(3)
        self.srv.sb("sync")
        self.sbs = self.srv.wait_ready(3)
        self.srv.t("select-window", "-t", "t:1")
        time.sleep(0.3)  # espera deliberada: deixa assentar qualquer desenho do inicio antes de contar

    def listings(self, pane, since):
        return [c for c in self.srv.calls()[since:] if c[1] == pane and c[2].startswith("list-panes")]

    def test_hidden_sidebars_do_not_list_panes_on_idle_ticks(self):
        srv = self.srv
        start = len(srv.calls())
        time.sleep(3.3)  # espera deliberada: >= 3 ticks de 1 s sem nenhum evento
        hidden = [len(self.listings(self.sbs[i], start)) for i in (2, 3)]
        visible = len(self.listings(self.sbs[1], start))
        self.assertGreaterEqual(visible, 2, "a sidebar visivel deveria seguir atualizando a cada 1 s")
        self.assertEqual(hidden, [0, 0], f"sidebars escondidas rodaram list-panes: {hidden}")

    def test_hidden_sidebar_probes_rarely(self):
        srv = self.srv
        start = len(srv.calls())
        time.sleep(3.3)  # espera deliberada: com sonda a cada 5 s cabe no maximo uma nesse intervalo
        probes = [len([c for c in srv.calls()[start:] if c[1] == self.sbs[i] and "window_active" in c[2]]) for i in (2, 3)]
        self.assertLessEqual(max(probes), 1, f"sondas de visibilidade demais nas escondidas: {probes}")

    def test_hidden_sidebar_redraws_within_probe_interval_after_becoming_visible_without_hooks(self):
        srv = self.srv
        bound = load_script().HIDDEN_PROBE
        real = [p for p in srv.t("list-panes", "-t", "t:3", "-F", "#{pane_id}").split() if p != self.sbs[3]][0]
        time.sleep(1.2)  # a sidebar da janela 2 ja esta escondida ha mais de um tick
        srv.t("select-pane", "-t", real, "-T", "mudou escondida")
        srv.t("select-window", "-t", "t:2")
        self.assertTrue(wait_until(lambda: "mudou escondida" in srv.capture(self.sbs[2]), timeout=bound + 2.0),
                        f"sidebar nao redesenhou ao ficar visivel:\n{srv.capture(self.sbs[2])}")

    def test_wake_signals_only_the_visible_sidebar(self):
        srv = self.srv
        # sincroniza com o tick da visivel: acabou de listar, o proximo so vem em ~1 s
        n = len(srv.calls())
        self.assertTrue(wait_until(lambda: self.listings(self.sbs[1], n), timeout=2.5), "visivel nao listou")
        start = len(srv.calls())
        srv.sb("wake")
        self.assertTrue(wait_until(lambda: self.listings(self.sbs[1], start), timeout=0.6),
                        "wake nao acordou a sidebar visivel")
        time.sleep(0.4)  # espera deliberada: se wake sinalizasse as escondidas, elas listariam nesse intervalo
        self.assertEqual([len(self.listings(self.sbs[i], start)) for i in (2, 3)], [0, 0],
                         "wake acordou sidebar escondida")


class DetachedSessions(unittest.TestCase):
    """Sessao sem cliente anexado: a janela ativa dela nao e "visivel" (nem `wake` nem o tick mexem nela)."""

    def setUp(self):
        self.srv = Server(hooks=False, shim=True)  # cliente anexado a sessao t
        self.addCleanup(self.srv.close)
        srv = self.srv
        srv.t("new-session", "-d", "-s", "u", "-x", "140", "-y", "40", "sleep 100000")
        srv.sb("sync")
        self.sb_t = srv.wait_ready(1)[1]
        self.sb_u = [p for p in srv.t("list-panes", "-s", "-t", "=u", "-F", f"#{{pane_id}}{SEP_}#{{@sidebar}}").splitlines()
                     if p.endswith(SEP_ + "1")][0].split(SEP_)[0]
        self.assertTrue(wait_until(lambda: srv.t("display", "-p", "-t", self.sb_u, "#{@sidebar-ready}") == "1"))
        time.sleep(0.3)  # espera deliberada: assenta o desenho do inicio antes de contar

    def listings(self, pane, since):
        return [c for c in self.srv.calls()[since:] if c[1] == pane and c[2].startswith("list-panes")]

    def test_detached_session_sidebar_does_not_list_panes_on_idle_ticks(self):
        start = len(self.srv.calls())
        time.sleep(3.3)  # espera deliberada: >= 3 ticks de 1 s sem evento
        self.assertGreaterEqual(len(self.listings(self.sb_t, start)), 2, "a sidebar da sessao anexada deveria atualizar")
        self.assertEqual(len(self.listings(self.sb_u, start)), 0, "sidebar de sessao sem cliente rodou list-panes")

    def test_wake_skips_detached_session(self):
        srv = self.srv
        n = len(srv.calls())
        self.assertTrue(wait_until(lambda: self.listings(self.sb_t, n), timeout=2.5))
        start = len(srv.calls())  # a anexada acabou de listar: o proximo tick so vem em ~1 s
        srv.sb("wake")
        self.assertTrue(wait_until(lambda: self.listings(self.sb_t, start), timeout=0.6), "wake nao acordou a anexada")
        time.sleep(0.4)  # espera deliberada: se wake sinalizasse a sessao sem cliente, ela listaria nesse intervalo
        self.assertEqual(len(self.listings(self.sb_u, start)), 0, "wake acordou sidebar de sessao sem cliente")

    def test_session_that_loses_its_client_stops_listing(self):
        self.srv.detach()
        time.sleep(1.6)  # espera deliberada: a sidebar so descobre no proximo tick que ficou escondida
        start = len(self.srv.calls())
        time.sleep(3.3)
        self.assertEqual(len(self.listings(self.sb_t, start)), 0, "sidebar da sessao desanexada segue listando")


class ReattachHook(unittest.TestCase):
    """README: o hook client-attached -> wake redesenha na hora quando a sessao volta a ter cliente."""

    def test_reattach_redraws_at_once_with_the_hook(self):
        srv = Server(hooks="wake")
        self.addCleanup(srv.close)
        srv.add_windows(2)
        srv.sb("sync")
        sbs = srv.wait_ready(2)
        srv.t("select-window", "-t", "t:1")
        srv.detach()
        time.sleep(1.6)  # espera deliberada: a sidebar descobre que ficou escondida
        real = [p for p in srv.t("list-panes", "-t", "t:2", "-F", "#{pane_id}").split() if p != sbs[2]][0]
        srv.t("select-pane", "-t", real, "-T", "mudou sem cliente")
        time.sleep(0.5)
        self.assertNotIn("mudou sem cliente", srv.capture(sbs[1]), "a sidebar sem cliente nao devia redesenhar")
        srv.attach()
        self.assertTrue(wait_until(lambda: "mudou sem cliente" in srv.capture(sbs[1]), timeout=1.5),
                        "reanexar nao acordou a sidebar (hook client-attached)")


class LogFile(unittest.TestCase):
    """Item 8a: o log abre sem seguir link simbolico e nao cresce sem limite."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="sblog-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        old = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.dir
        self.addCleanup(lambda: os.environ.pop("XDG_RUNTIME_DIR", None) if old is None else os.environ.update(XDG_RUNTIME_DIR=old))
        self.mod = load_script()
        self.log = os.path.join(self.dir, "tmux-sidebar.log")

    def fail(self, msg="x"):
        try:
            raise ValueError(msg)
        except ValueError:
            self.mod.log_error()

    def test_planted_symlink_is_not_followed(self):
        target = os.path.join(self.dir, "alvo")
        open(target, "w").close()
        os.symlink(target, self.log)
        self.fail()  # nao pode levantar
        self.assertEqual(os.path.getsize(target), 0, "o log escreveu atraves do link simbolico")

    def test_new_log_is_private(self):
        self.fail()
        self.assertEqual(os.stat(self.log).st_mode & 0o777, 0o600)

    def test_log_is_capped(self):
        with open(self.log, "w") as f:
            f.write("x" * 300_000)
        self.fail("alternado")
        self.assertLess(os.path.getsize(self.log), 256 * 1024, "log passou do limite")
        with open(self.log) as f:
            self.assertIn("ValueError: alternado", f.read())


class DeadTty(unittest.TestCase):
    """Item 8a: se o tty some (EOF/EIO) a sidebar sai em vez de girar para sempre no tratamento de erro."""

    def test_sidebar_exits_when_its_pty_is_closed(self):
        srv = Server(hooks=False)
        self.addCleanup(srv.close)
        master, slave = pty.openpty()
        env = dict(srv.env, TMUX_PANE=srv.t("display", "-p", "-t", "t:1", "#{pane_id}"))
        # SIGHUP ignorado (herdado pelo exec): sem isso o kernel mataria o processo e nao haveria o que testar
        proc = subprocess.Popen(["sh", "-c", f'trap "" HUP; exec {srv.script} run'], stdin=slave, stdout=slave,
                                stderr=subprocess.DEVNULL, env=env, start_new_session=True)
        self.addCleanup(proc.kill)
        os.close(slave)
        self.assertTrue(wait_until(lambda: b"\x1b[?1049h" in os.read(master, 65536), timeout=4.0), "sidebar nao iniciou")
        time.sleep(0.5)  # espera deliberada: deixa o primeiro desenho terminar
        os.close(master)  # o lado do terminal some
        try:
            proc.wait(timeout=4.0)
        except subprocess.TimeoutExpired:
            self.fail("a sidebar continuou viva depois que o tty fechou")


if __name__ == "__main__":
    unittest.main()
