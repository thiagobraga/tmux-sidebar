import errno
import os
import re
import select
import signal
import sys
import termios
import time
import traceback
import tty

from sidebar.core import is_visible, runtime_path, tmux
from sidebar.ctl import new_detached, reap_children
from sidebar.render import HOVER, render


HIDDEN_PROBE = 5.0  # segundos entre as sondas de visibilidade de uma sidebar escondida (sem hooks `wake`)


LOG_MAX = 256 * 1024


EMPTY_CLICK = [0.0]  # instante do ultimo clique em area vazia (duplo clique abre aba)


MOUSE_RE = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])")


# prefixo de sequencia ainda incompleta (a leitura do terminal pode parti-la no meio)
PARTIAL_RE = re.compile(r"\x1b(\[(<\d*(;\d*(;\d*)?)?)?)?\Z")


LAST_ERROR = [None]


def parse_input(buf):
    """Entrada do terminal -> (eventos, resto). O resto e um prefixo incompleto, guardado para a proxima leitura."""
    events = []
    while buf:
        m = MOUSE_RE.match(buf)
        if m:
            events.append(("mouse", int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)))
            buf = buf[m.end():]
        elif buf.startswith("\x1b[I"):
            events.append(("focus", True))
            buf = buf[3:]
        elif buf.startswith("\x1b[O"):
            events.append(("focus", False))
            buf = buf[3:]
        elif PARTIAL_RE.match(buf) and len(buf) <= 32:
            break
        else:
            buf = buf[1:]
    return events, buf


def log_error():
    # traceback no log ($XDG_RUNTIME_DIR/tmux-sidebar.log); o mesmo erro repetido por volta nao enche o arquivo
    tb = traceback.format_exc()
    if tb == LAST_ERROR[0]:
        return
    LAST_ERROR[0] = tb
    path = runtime_path("tmux-sidebar.log")
    try:
        # O_NOFOLLOW: link simbolico plantado no lugar do log nao e seguido; qualquer falha so desiste de logar
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            if os.fstat(fd).st_size > LOG_MAX:
                os.ftruncate(fd, 0)  # limite simples: passou de 256 KB, recomeca
            os.write(fd, f"{time.strftime('%F %T')} pane {os.environ.get('TMUX_PANE', '')}\n{tb}\n".encode("utf-8", "replace"))
        finally:
            os.close(fd)
    except OSError:
        pass


def run():
    me = os.environ.get("TMUX_PANE", "")
    session = tmux("display", "-p", "-t", me, "#{session_id}")
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    tty.setcbreak(fd)
    sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1003h\x1b[?1006h\x1b[?1004h")
    sys.stdout.flush()
    rows = []
    last = None
    width = 26
    hidden = False  # a janela estava escondida no ultimo desenho
    probe_at = 0.0  # proxima sonda de visibilidade (so escondida)
    asked = None  # (largura pedida, largura da janela, largura do pane) do ultimo resize-pane
    last_mouse = time.time()
    # SIGWINCH (do tmux ou de um hook) acorda o select via pipe: redesenho imediato, sem polling rapido
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    signal.set_wakeup_fd(wake_w)
    signal.signal(signal.SIGWINCH, lambda *_: None)
    def draw():
        nonlocal last, width, hidden, probe_at, asked, session
        geo = {}
        # `rows` so troca depois dos retornos antecipados (largura errada, sem geo): clique/hover usam as linhas do ultimo frame calculado para a tela
        fresh = []
        # uma unica chamada ao tmux por redesenho
        lines = render(session, fresh, width, me, geo)
        if not geo:
            # a janela da sidebar pode ter mudado de sessao (move-window, join-pane): acha a sessao atual dela e desenha essa
            now = tmux("display", "-p", "-t", me, "#{session_id}")
            if not now or now == session:
                return
            session = now
            lines = render(session, fresh, width, me, geo)
            if not geo:
                return
        if geo["w"] != width:
            width = geo["w"]
            lines = render(session, fresh, width, me, geo)
        if str(width) != geo["want"] and geo["visible"] and asked != (geo["want"], geo["ww"], width):
            # pede a largura, mas segue desenhando na atual: em janela estreita o tmux pode nao alcancar @sidebar-width
            # (so repete o pedido se a largura pedida, a da janela ou a do pane mudou: nao insiste a cada desenho)
            asked = (geo["want"], geo["ww"], width)
            tmux("resize-pane", "-t", me, "-x", geo["want"])
        hidden = not geo["visible"]
        if hidden:
            probe_at = time.time() + HIDDEN_PROBE
        # desenha mesmo escondida: o frame guardado pelo tmux fica sempre atual
        rows[:] = fresh
        h = geo["h"]
        frame = "\x1b[H" + "".join(f"{ln}\x1b[K\r\n" for ln in lines[:h - 1]) + "\x1b[J"
        if frame != last:
            sys.stdout.write(frame)
            sys.stdout.flush()
            last = frame
    def bounce():
        # devolve o foco para o painel real da janela
        tmux("select-pane", "-t", me, "-l")
    try:
        draw()
        tmux("set", "-p", "-t", me, "@sidebar-ready", "1")
        buf = ""
        while True:
            # erro numa volta do laco vai para o log e a sidebar segue viva (o pane nasce com exec: se o processo morre, a sidebar some)
            try:
                r, _, _ = select.select([fd, wake_r], [], [], 1.0)
                reap_children()
                # o tmux nao avisa quando o mouse sai da sidebar: sem evento por ~2 s, some o x do hover
                if HOVER[0] is not None and fd not in r and time.time() - last_mouse > 2:
                    HOVER[0] = None
                if wake_r in r:
                    try:
                        os.read(wake_r, 4096)
                    except BlockingIOError:
                        pass
                    draw()
                if not r:
                    # escondida: sem list-panes; de tempos em tempos (os hooks `wake` sao o caminho normal) so confere
                    # se a janela voltou a ficar ativa e a sessao a ter cliente
                    if hidden:
                        if time.time() < probe_at:
                            continue
                        probe_at = time.time() + HIDDEN_PROBE
                        active, _, attached = tmux("display", "-p", "-t", me, "#{window_active} #{session_attached}").partition(" ")
                        if not is_visible(active, attached):
                            continue
                    draw()
                    continue
                if fd not in r:
                    continue
                data = os.read(fd, 4096)
                if not data:
                    break  # EOF: o terminal sumiu
                buf += data.decode("utf-8", "ignore")
                events, buf = parse_input(buf)
                for ev in events:
                    if ev[0] == "mouse":
                        _, btn, _x, y, kind = ev
                        last_mouse = time.time()
                        if btn >= 32 and btn not in (64, 65):
                            # movimento do mouse: so redesenha quando muda a linha sob o cursor
                            row = rows[y - 1] if 0 < y <= len(rows) else None
                            hv = y - 1 if row and row[0] == "pane" else None
                            if hv != HOVER[0]:
                                HOVER[0] = hv
                                draw()
                            continue
                        if btn in (64, 65) and kind == "M":
                            # so troca de janela (na sessao da sidebar); o foco so volta ao painel real se a propria sidebar estava ativa
                            tmux("select-window", "-t", f"{session}:{'+' if btn == 65 else '-'}", ";",
                                 "if-shell", "-F", "-t", me, "#{pane_active}", f"select-pane -t {me} -l")
                        elif (kind == "M" and btn == 0) or (kind == "m" and btn in (0, 1)):
                            row = rows[y - 1] if 0 < y <= len(rows) else None
                            xhit = bool(row and row[0] == "pane" and _x >= width - 3 and HOVER[0] == y - 1)
                            if btn == 0 and xhit != (kind == "m"):
                                # clique no x: ignora o apertar, age no soltar
                                if kind == "M":
                                    draw()
                                    continue
                            if kind == "m" and btn == 0 and not xhit:
                                continue
                            if row is not None and kind == "M" and btn == 0:
                                EMPTY_CLICK[0] = 0.0  # clique numa linha de verdade no meio: o duplo clique em area vazia recomeca
                            if row and row[0] == "new" and btn == 0 and (y > 1 or _x >= width - 3):
                                new_detached(tmux("display", "-p", "-t", session, "#{pane_current_path}"))
                            elif row and row[0] == "pane":
                                wid, pid, npanes = row[1]
                                if btn == 1 or xhit:
                                    # age no SOLTAR do botao: fechar no apertar troca o foco antes do release e o terminal cola a selecao
                                    # ultimo painel real: fecha a janela de uma vez (senao sobra so a sidebar)
                                    tmux("kill-window" if npanes == 1 else "kill-pane", "-t", wid if npanes == 1 else pid)
                                else:
                                    tmux("select-window", "-t", wid, ";", "select-pane", "-t", pid)
                            elif row is None and btn == 0 and kind == "M":
                                # duplo clique em area vazia (linha em branco ou abaixo da lista): nova aba, pelo processo solto
                                t = time.time()
                                if t - EMPTY_CLICK[0] < 0.4:
                                    EMPTY_CLICK[0] = 0.0
                                    new_detached(tmux("display", "-p", "-t", session, "#{pane_current_path}"))
                                else:
                                    EMPTY_CLICK[0] = t
                        HOVER[0] = None
                        draw()
                        continue
                    if ev[1]:
                        bounce()
                        draw()
            except OSError as e:
                if e.errno in (errno.EBADF, errno.EIO):
                    break  # tty sumiu: sair em vez de girar no tratamento de erro
                log_error()
                time.sleep(1)
            except Exception:
                log_error()
                time.sleep(1)
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            sys.stdout.write("\x1b[?1004l\x1b[?1006l\x1b[?1003l\x1b[?1000l\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
        except (termios.error, OSError):
            pass  # tty ja foi embora: nada a restaurar
