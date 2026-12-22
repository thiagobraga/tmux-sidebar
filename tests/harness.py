"""Infra de teste: servidor tmux isolado + helpers (usado por repro.py e test_sidebar.py).

Nada aqui toca no tmux do usuario: o servidor vive num socket temporario (tmux -S)
e o script e copiado para um diretorio temporario.
"""
import fcntl
import importlib.util
import os
import pty
import re
import shutil
import struct
import sys
import subprocess
import tempfile
import termios
import threading
import time
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
# SIDEBAR_SCRIPT permite rodar os testes contra outra copia do script (ex.: o HEAD antigo)
SCRIPT = os.path.realpath(os.environ.get("SIDEBAR_SCRIPT") or os.path.join(HERE, "..", "tmux-sidebar"))
README = os.path.join(HERE, "..", "README.md")
SEP = "\x1f"
SGR = re.compile(r"\x1b\[([0-9;]*)m")
HOOKS = ["session-window-changed", "after-select-pane", "after-split-window",
         "window-linked", "window-unlinked", "after-kill-pane"]
WAKE_HOOKS = HOOKS + ["client-attached"]


class Server:
    """Servidor tmux proprio, com uma copia do script (pkill do teste so acha as copias dele)."""

    def __init__(self, script=SCRIPT, hooks=False, shim=False, attached=True, conf=False):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="sbtest-"))
        self.sock = os.path.join(self.dir, "sock")
        self.script = os.path.join(self.dir, "tmux-sidebar")
        shutil.copy(script, self.script)
        os.chmod(self.script, 0o755)
        pkg = os.path.join(os.path.dirname(script), "sidebar")
        if os.path.isdir(pkg):
            shutil.copytree(pkg, os.path.join(self.dir, "sidebar"), ignore=shutil.ignore_patterns("__pycache__"))
        # o script chama "tmux" sem -S: o TMUX do ambiente aponta para este servidor
        self.env = {k: v for k, v in os.environ.items() if k != "TMUX_PANE"}
        self.env["TMUX"] = f"{self.sock},0,0"
        self._saved = None
        self._client = self._master = self._drain = None
        try:
            self.t("-f", "/dev/null", "new-session", "-d", "-s", "t", "-x", "140", "-y", "40", "sleep 100000")
            # sh nao le ~/.zshenv & cia: o PATH do servidor (shim, bin falso) chega intacto aos panes
            for o in (["base-index", "1"], ["@sidebar-width", "26"], ["focus-events", "on"], ["default-shell", "/bin/sh"]):
                self.t("set", "-g", *o)
            self.t("move-window", "-s", "t:0", "-t", "t:1")
            # o log de erros da sidebar (XDG_RUNTIME_DIR) fica no diretorio do teste, nunca no do usuario
            self.t("set-environment", "-g", "XDG_RUNTIME_DIR", self.dir)
            self.log = os.path.join(self.dir, "tmux.log")
            if shim:
                self._install_shim()
            if conf:
                # primeiro o README: os `set-hook -g` dele substituem o indice 0 e apagariam os hooks do teste
                self.source_readme()
            if hooks == "wake":
                # hooks recomendados no README: so acordam as sidebars visiveis
                for h in WAKE_HOOKS:
                    self.t("set-hook", "-g", h, f"run-shell -b \"{self.script} wake\"")
            elif hooks:
                # igual ao ~/.tmux.conf: cada hook acorda todas as sidebars com SIGWINCH
                pat = f"[{self.script[0]}]{self.script[1:]} run"
                for h in HOOKS:
                    self.t("set-hook", "-g", h, f"run-shell -b \"pkill -WINCH -f '{pat}'\"")
            if attached:
                self.attach()
        except BaseException:
            self.close()
            raise

    def source_readme(self):
        """Aplica o trecho de tmux.conf do README (a fonte da verdade): o teste usa a configuracao que o usuario copia."""
        with open(README) as f:
            # o bloco logo depois de "No `~/.tmux.conf`:" (nao o primeiro bloco tmux qualquer do arquivo)
            m = re.search(r"No `~/\.tmux\.conf`:\s*```tmux\n(.*?)```", f.read(), re.S)
        if not m:
            raise RuntimeError("trecho de tmux.conf nao encontrado no README")
        path = os.path.join(self.dir, "readme.conf")
        with open(path, "w") as f:
            f.write(m.group(1).replace("~/.local/bin/tmux-sidebar", self.script))
        r = subprocess.run(["tmux", "-S", self.sock, "source-file", path], capture_output=True, text=True)
        if r.returncode or r.stderr:
            raise RuntimeError(f"trecho do README com erro: {r.stderr}")

    def click(self, x, y, button=0):
        """Clique no terminal de fora (o pty do cliente): o tmux o trata como mouse de verdade e roda os binds."""
        os.write(self._master, f"\x1b[<{button};{x};{y}M\x1b[<{button};{x};{y}m".encode())

    def attach(self):
        """Cliente de verdade preso a um pty: sem ele a sessao e "detached" e nenhuma sidebar conta como visivel."""
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 140, 0, 0))
        env = {k: v for k, v in self.env.items() if k != "TMUX"}
        env["TERM"] = "xterm-256color"
        self._client = subprocess.Popen(["tmux", "-S", self.sock, "attach", "-t", "t"], stdin=slave, stdout=slave,
                                        stderr=slave, env=env, start_new_session=True)
        os.close(slave)
        self._master = master

        def drain():
            try:
                while os.read(master, 65536):
                    pass
            except OSError:
                pass

        self._drain = threading.Thread(target=drain, daemon=True)
        self._drain.start()
        if not wait_until(lambda: self.t("display", "-p", "-t", "t", "#{session_attached}") == "1", timeout=5.0):
            raise RuntimeError("cliente nao anexou")

    def detach(self):
        self.t("detach-client", "-s", "t")
        self._reap_client()

    def _reap_client(self):
        if self._client:
            try:
                self._client.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._client.kill()
            self._client = None
            self._drain.join(timeout=2)
            os.close(self._master)

    def _install_shim(self):
        """`tmux` falso no PATH do servidor: registra (pid pai, pane, argv) e chama o tmux de verdade.

        So os panes deste servidor herdam o PATH (PATH do cliente que cria o pane): o resto do sistema nao muda.
        """
        d = os.path.join(self.dir, "shim")
        os.mkdir(d)
        with open(os.path.join(d, "tmux"), "w") as f:
            f.write(f'#!/bin/sh\nprintf \'%s\\t%s\\t%s\\n\' "$PPID" "$TMUX_PANE" "$*" >> "{self.log}"\n'
                    f'exec {shutil.which("tmux")} "$@"\n')
        os.chmod(os.path.join(d, "tmux"), 0o755)
        self.set_path(f"{d}:{os.environ['PATH']}")

    def set_path(self, path):
        # o tmux copia o PATH do cliente que cria o pane (set-environment nao vale para PATH): aqui o cliente e o srv.sb()
        self.env["PATH"] = path

    def calls(self):
        """chamadas ao tmux feitas pelos panes (precisa de shim=True): [(pid pai, pane, argv)]"""
        try:
            with open(self.log) as f:
                return [tuple(l.rstrip("\n").split("\t", 2)) for l in f if l.count("\t") == 2]
        except FileNotFoundError:
            return []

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
        out = self.t("list-panes", "-s", "-t", "=t", "-F", f"#{{window_index}}{SEP}#{{pane_id}}{SEP}#{{@sidebar}}")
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
        forget_package()
        loader = SourceFileLoader("sidebar_under_test", self.script)
        spec = importlib.util.spec_from_loader("sidebar_under_test", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod

    def close(self):
        self.t("kill-server")
        self._reap_client()
        shutil.rmtree(self.dir, ignore_errors=True)
        if self._saved:
            for k, v in zip(("TMUX", "TMUX_PANE"), self._saved):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            self._saved = None


def forget_package():
    """Cada carga do script comeca do zero: o pacote `sidebar` em cache traria o estado (HOVER, EMPTY_SINCE) da carga anterior."""
    for name in [n for n in sys.modules if n == "sidebar" or n.startswith("sidebar.")]:
        del sys.modules[name]


def load_script(script=SCRIPT):
    """Carrega o script como modulo (sem tmux): para testar funcoes puras."""
    forget_package()
    loader = SourceFileLoader("sidebar_pure", script)
    spec = importlib.util.spec_from_loader("sidebar_pure", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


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
