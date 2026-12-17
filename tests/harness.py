"""Infra de teste: servidor tmux isolado + helpers (usado por repro.py e test_sidebar.py).

Nada aqui toca no tmux do usuario: o servidor vive num socket temporario (tmux -S)
e o script e copiado para um diretorio temporario.
"""
import importlib.util
import os
import re
import shutil
import subprocess
import tempfile
import time
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
# SIDEBAR_SCRIPT permite rodar os testes contra outra copia do script (ex.: o HEAD antigo)
SCRIPT = os.path.realpath(os.environ.get("SIDEBAR_SCRIPT") or os.path.join(HERE, "..", "tmux-sidebar"))
SEP = "\x1f"
SGR = re.compile(r"\x1b\[([0-9;]*)m")
HOOKS = ["session-window-changed", "after-select-pane", "after-split-window",
         "window-linked", "window-unlinked", "after-kill-pane"]


class Server:
    """Servidor tmux proprio, com uma copia do script (pkill do teste so acha as copias dele)."""

    def __init__(self, script=SCRIPT, hooks=False):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="sbtest-"))
        self.sock = os.path.join(self.dir, "sock")
        self.script = os.path.join(self.dir, "tmux-sidebar")
        shutil.copy(script, self.script)
        os.chmod(self.script, 0o755)
        # o script chama "tmux" sem -S: o TMUX do ambiente aponta para este servidor
        self.env = {k: v for k, v in os.environ.items() if k != "TMUX_PANE"}
        self.env["TMUX"] = f"{self.sock},0,0"
        self._saved = None
        try:
            self.t("-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "140", "-y", "40", "sleep 100000")
            for o in (["base-index", "1"], ["@sidebar-width", "26"], ["focus-events", "on"]):
                self.t("set", "-g", *o)
            self.t("move-window", "-s", "t:0", "-t", "t:1")
            if hooks:
                # igual ao ~/.tmux.conf: cada hook acorda todas as sidebars com SIGWINCH
                pat = f"[{self.script[0]}]{self.script[1:]} run"
                for h in HOOKS:
                    self.t("set-hook", "-g", h, f"run-shell -b \"pkill -WINCH -f '{pat}'\"")
        except BaseException:
            self.close()
            raise

    def t(self, *args):
        r = subprocess.run(["tmux", "-S", self.sock, *args], capture_output=True, text=True)
        return r.stdout.rstrip("\n")

    def sb(self, *args):
        subprocess.run([self.script, *args], env=self.env, capture_output=True, text=True)

    def add_windows(self, n):
        for i in range(2, n + 1):
            self.t("new-window", "-d", "-t", f"t:{i}", "sleep 100000")
        for i in range(1, n + 1):
            self.t("select-pane", "-t", f"t:{i}.0", "-T", f"aba {i}")

    def sidebars(self):
        """{indice da janela: pane da sidebar}"""
        out = self.t("list-panes", "-s", "-t", "t", "-F", f"#{{window_index}}{SEP}#{{pane_id}}{SEP}#{{@sidebar}}")
        res = {}
        for line in out.splitlines():
            idx, pid, flag = line.split(SEP)
            if flag == "1":
                res[int(idx)] = pid
        return res

    def script_panes(self):
        """ids de todos os panes cujo comando de inicio e o script (sidebars, marcadas ou nao)"""
        out = self.t("list-panes", "-a", "-F", f"#{{pane_id}}{SEP}#{{pane_start_command}}")
        return {l.split(SEP)[0] for l in out.splitlines() if self.script in l}

    def wait_ready(self, n, timeout=8.0):
        end = time.time() + timeout
        while time.time() < end:
            sbs = self.sidebars()
            if len(sbs) == n and all(self.t("display", "-p", "-t", p, "#{@sidebar-ready}") == "1" for p in sbs.values()):
                return sbs
            time.sleep(0.05)
        raise RuntimeError(f"sidebars nao ficaram prontas: {self.sidebars()}")

    def capture(self, pane):
        return self.t("capture-pane", "-p", "-e", "-t", pane)

    def active_window_id(self):
        return self.t("display", "-p", "-t", "t:", "#{window_id}")

    def use_in_process(self):
        """Aponta o TMUX deste processo para o servidor isolado (para chamar o script como modulo)."""
        self._saved = (os.environ.get("TMUX"), os.environ.get("TMUX_PANE"))
        os.environ["TMUX"] = f"{self.sock},0,0"
        os.environ.pop("TMUX_PANE", None)

    def load_module(self):
        """Carrega a copia do script como modulo; os tmux() dele caem neste servidor."""
        self.use_in_process()
        loader = SourceFileLoader("sidebar_under_test", self.script)
        spec = importlib.util.spec_from_loader("sidebar_under_test", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod

    def close(self):
        self.t("kill-server")
        shutil.rmtree(self.dir, ignore_errors=True)
        if self._saved:
            for k, v in zip(("TMUX", "TMUX_PANE"), self._saved):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            self._saved = None


def wait_until(fn, timeout=3.0, interval=0.03):
    """Repete fn() ate devolver algo verdadeiro; devolve o valor ou o ultimo (falso) no timeout."""
    end = time.time() + timeout
    v = fn()
    while not v and time.time() < end:
        time.sleep(interval)
        v = fn()
    return v


def highlighted(capture):
    """(indice da aba destacada, texto da linha) no frame capturado com -e."""
    for line in capture.splitlines():
        if any("7" in m.split(";") for m in SGR.findall(line)):
            text = SGR.sub("", line).strip()
            tok = text.split()[0] if text else ""
            return (int(tok) if tok.isdigit() else None), text
    return None, ""


def send(srv, pane, seq):
    srv.t("send-keys", "-t", pane, "-H", *(f"{ord(c):02x}" for c in seq))


def hover(srv, pane, y, x=5):
    send(srv, pane, f"\x1b[<35;{x};{y}M")


def mouse(srv, pane, y, x=5):
    # passa o mouse na linha (liga o hover/x), aperta e solta, como o tmux entrega com mouse on
    send(srv, pane, f"\x1b[<35;{x};{y}M\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m")


def stale_trial(srv, sbs, cur, target, limit=1.5):
    """Clica na aba `target` pela sidebar de `cur` e mede quanto tempo a sidebar nova fica errada."""
    mouse(srv, sbs[cur], y=target + 1)
    t0 = time.perf_counter()
    switched = wrong = None
    while time.perf_counter() - t0 < limit:
        out = srv.t("display", "-p", "-t", "t:", "#{window_index}", ";", "capture-pane", "-p", "-e", "-t", sbs[target])
        first, _, cap = out.partition("\n")
        dt = (time.perf_counter() - t0) * 1000
        if first.strip() != str(target):
            time.sleep(0.02)
            continue
        switched = switched if switched is not None else dt
        idx, text = highlighted(cap)
        if idx == target:
            return dict(ms=(dt - switched) if wrong else 0.0, wrong=wrong, switched=True)
        wrong = wrong or text or "(nenhuma linha destacada)"
        time.sleep(0.02)
    return dict(ms=None, wrong=wrong, switched=switched is not None)
