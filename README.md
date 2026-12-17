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
set-hook -g session-window-changed 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g after-select-pane 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g after-split-window 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g window-linked 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g window-unlinked 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g after-kill-pane 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g client-attached 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
bind -n M-b run-shell "~/.local/bin/tmux-sidebar toggle"
run-shell -b "~/.local/bin/tmux-sidebar sync"
```

## Comandos

- `tmux-sidebar sync`: cria a sidebar nas janelas que não têm (ou remove todas se desligada).
- `tmux-sidebar toggle`: liga/desliga (Alt+b).
- `tmux-sidebar wake`: redesenha na hora só as sidebars visíveis (janela ativa de uma sessão com cliente anexado).
- `tmux-sidebar run`: o loop de desenho, roda dentro do pane da sidebar.

## Hooks de redesenho

- Os hooks `wake` acima fazem a sidebar atualizar na hora, sem esperar o ciclo de 1 s.
- Visível = janela ativa de uma sessão que tem cliente anexado. Só essas são acordadas.
- Sessão sem cliente (detached) não conta: as sidebars dela ficam paradas até alguém anexar.
- `client-attached` faz a sidebar redesenhar na hora quando você volta para a sessão.
- Não use `pkill -WINCH` nos hooks: acorda todas as sidebars, de todas as sessões.
- Sidebar visível atualiza a cada 1 s.
- Sidebar escondida não lista os panes: a cada ~5 s só pergunta ao tmux se voltou a ficar visível.
- Sem os hooks tudo continua funcionando, só com até ~5 s de atraso ao voltar para uma janela.

## Erros

- Se a sidebar falhar, ela segue rodando e grava o erro em `$XDG_RUNTIME_DIR/tmux-sidebar.log` (ou na pasta temporária).
- O log tem no máximo 256 KB: passou disso, recomeça do zero.
- Se o terminal da sidebar sumir, ela encerra.

## Limites conhecidos

- Estado "erro" (vermelho) ainda não é detectado.
- Depois de restaurar com tmux-resurrect, rode `tmux-sidebar sync`.
