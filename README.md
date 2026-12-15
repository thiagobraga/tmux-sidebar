# tmux-sidebar

Sidebar de abas para o tmux, no estilo da lista de terminais do VSCode.

- Uma sidebar por janela, mostrando todas as abas (janelas) da sessão atual.
- Janela com splits vira uma árvore (`┌ ├ └`), uma linha por pane.
- Ícone do agente: `✳` Claude, `◆` opencode, `◎` Codex, `$` shell.
- Cor: verde = trabalhando, laranja = chamou atenção (sino), sem cor = normal.
- Mouse: clique seleciona, clique do meio fecha o pane, `+` cria aba, scroll troca de aba.
- Sem cor de fundo fixa: funciona em tema claro e escuro.

## Instalar

```sh
ln -s /p/projects/tmux-sidebar/tmux-sidebar ~/.local/bin/tmux-sidebar
```

No `~/.tmux.conf`:

```tmux
set -g focus-events on
set -g @sidebar-side left     # left | right
set -g @sidebar-width 26
set-hook -g after-new-window 'run-shell -b "~/.local/bin/tmux-sidebar sync"'
set-hook -g after-new-session 'run-shell -b "~/.local/bin/tmux-sidebar sync"'
bind -n M-b run-shell "~/.local/bin/tmux-sidebar toggle"
run-shell -b "~/.local/bin/tmux-sidebar sync"
```

## Comandos

- `tmux-sidebar sync`: cria a sidebar nas janelas que não têm (ou remove todas se desligada).
- `tmux-sidebar toggle`: liga/desliga (Alt+b).
- `tmux-sidebar run`: o loop de desenho, roda dentro do pane da sidebar.

## Limites conhecidos

- Estado "erro" (vermelho) ainda não é detectado.
- Depois de restaurar com tmux-resurrect, rode `tmux-sidebar sync`.
