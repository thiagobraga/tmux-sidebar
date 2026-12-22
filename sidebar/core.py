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
    # mesmo criterio no sync e no snapshot: marca @sidebar OU comando de inicio (a marca so entra depois da criacao do pane)
    return flag == "1" or "tmux-sidebar run" in start


def is_visible(active, attached):
    # visivel = janela ativa da sessao E sessao com cliente anexado (o window_active de sessao detached continua 1)
    return active == "1" and attached.isdigit() and int(attached) > 0


def runtime_path(name):
    # $XDG_RUNTIME_DIR (privada do usuario) primeiro, se a pasta existir; sem ela, a pasta temporaria
    base = os.environ.get("XDG_RUNTIME_DIR")
    return os.path.join(base if base and os.path.isdir(base) else tempfile.gettempdir(), name)
