import fcntl
import os
import signal
import subprocess
import sys
import time

from sidebar.core import SEP, is_sidebar, is_visible, opt, runtime_path, tmux


CHILDREN = []  # processos `new` soltos pelo clique em "+ nova aba"


def sidebar_panes():
    out = tmux("list-panes", "-a", "-F", f"#{{pane_id}}{SEP}#{{window_id}}{SEP}#{{@sidebar}}{SEP}#{{pane_start_command}}")
    res = []
    for line in out.splitlines():
        pid, wid, flag, start = (line.split(SEP) + ["", "", "", ""])[:4]
        if is_sidebar(flag, start):
            res.append((pid, wid))
    return res


def lock_sync():
    # O_NOFOLLOW e sem truncar: link simbolico plantado no lugar do lock nao e seguido nem apaga o alvo.
    # Se nao der para abrir, o sync segue sem lock (sidebar repetida por corrida o proximo sync fecha)
    try:
        fd = os.open(runtime_path(f"tmux-sidebar-{os.getuid()}.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return None
    lock = os.fdopen(fd, "r+")  # o lock vale enquanto o objeto viver (ate o fim do sync)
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
    # panes restaurados pelo resurrect: titulo "sidebar" mas sem ser sidebar de verdade (viraram shell); a sidebar real fica
    out = tmux("list-panes", "-a", "-F", f"#{{pane_id}}{SEP}#{{pane_title}}{SEP}#{{@sidebar}}{SEP}#{{pane_start_command}}")
    for line in out.splitlines():
        pid, title, flag, start = (line.split(SEP) + ["", "", "", ""])[:4]
        if title == "sidebar" and not is_sidebar(flag, start):
            tmux("kill-pane", "-t", pid)
    sync()


def new(path=None):
    # a sidebar nasce primeiro e o shell nasce ja na largura final: nada e redimensionado
    side = opt("@sidebar-side", "left")
    width = int(opt("@sidebar-width", "26"))
    path = path or tmux("display", "-p", "#{pane_current_path}")
    me = os.path.realpath(sys.argv[0])
    target = os.environ.get("TMUX_PANE", "")
    where = ["-t", tmux("display", "-p", "-t", target, "#{session_id}") + ":"] if target else []
    if opt("@sidebar-enabled", "on") != "on":
        # sidebar desligada: janela normal no diretorio, ja selecionada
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
    # espera a sidebar desenhar o primeiro frame (ate 0,6 s) antes de mostrar a janela
    for _ in range(60):
        if tmux("display", "-p", "-t", sb, "#{@sidebar-ready}") == "1":
            break
        time.sleep(0.01)
    # so mostra a janela depois de pronta (sidebar + shell no lugar): sem frame intermediario
    tmux("select-window", "-t", wid)


def reap_children():
    CHILDREN[:] = [c for c in CHILDREN if c.poll() is None]  # colhe os que ja terminaram (sem zumbis)


def new_detached(path):
    # o new() espera ate 0,6 s pela sidebar nova: roda em processo proprio para nao travar os cliques do laco
    # (o ambiente segue junto: TMUX_PANE faz o new() criar a janela na mesma sessao)
    reap_children()
    CHILDREN.append(subprocess.Popen([os.path.realpath(sys.argv[0]), "new", path], start_new_session=True,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))


def wake():
    # SIGWINCH so nas sidebars visiveis: as escondidas conferem a propria visibilidade sozinhas
    out = tmux("list-panes", "-a", "-F", f"#{{pane_pid}}{SEP}#{{window_active}}{SEP}#{{session_attached}}{SEP}#{{@sidebar}}{SEP}#{{pane_start_command}}")
    for line in out.splitlines():
        pid, active, attached, flag, start = (line.split(SEP) + ["", "", "", "", ""])[:5]
        if is_visible(active, attached) and is_sidebar(flag, start):
            try:
                os.kill(int(pid), signal.SIGWINCH)
            except (ValueError, OSError):
                pass


def nav(direction):
    # anda pelos panes reais de todas as abas da sessao, em ordem (panes da janela, depois a proxima aba), dando a volta nas pontas
    target = os.environ.get("TMUX_PANE", "")
    where = ["-t", target] if target else []
    session = tmux("display", "-p", *where, "#{session_id}")
    out = tmux("list-panes", "-s", "-t", session, "-F",
               SEP.join(["#{window_id}", "#{window_active}", "#{pane_id}", "#{pane_active}", "#{@sidebar}", "#{pane_start_command}"]))
    flat, cur = [], None
    for line in out.splitlines():
        f = line.split(SEP)
        if len(f) < 6 or is_sidebar(f[4], f[5]):
            continue
        if cur is None and f[1] == "1":
            cur = len(flat)  # sem pane ativo real (sidebar ativa): comeca no primeiro pane da aba ativa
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
