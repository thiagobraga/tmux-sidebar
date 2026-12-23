# tmux-sidebar

Sidebar de abas para o tmux, no estilo da lista de terminais do VSCode.

- Uma sidebar por janela, mostrando todas as abas (janelas) da sessão atual.
- Janela com splits vira uma árvore (`┌ ├ └`), uma linha por pane.
- Ícone do agente: `✳` Claude, `◆` opencode, `◎` Codex, `$` shell.
- Cor: verde = trabalhando, laranja = chamou atenção (sino), sem cor = normal.
- Mouse: clique seleciona, clique do meio fecha o pane, `+` cria aba, scroll troca de aba.
- Duplo clique na área vazia da sidebar (linha em branco ou abaixo da lista) também cria uma aba.
- Sem cor de fundo fixa: funciona em tema claro e escuro.

## Instalar

```sh
ln -s /p/projects/tmux-sidebar/tmux-sidebar ~/.local/bin/tmux-sidebar
```

No `~/.tmux.conf`:

```tmux
set -g focus-events on
set -g mouse on
set -g @sidebar-side left     # left | right
set -g @sidebar-width 26
set-hook -g after-new-session 'run-shell -b "~/.local/bin/tmux-sidebar sync"'
set-hook -g session-window-changed 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g after-select-pane 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g after-split-window 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g window-linked 'run-shell -b "~/.local/bin/tmux-sidebar sync ; ~/.local/bin/tmux-sidebar wake"'
set-hook -g window-unlinked 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g after-kill-pane 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
set-hook -g client-attached 'run-shell -b "~/.local/bin/tmux-sidebar wake"'
bind -n MouseDown1Pane if -F '#{@sidebar}' 'send -M' 'select-pane -t= ; send -M'
bind -n MouseDown2Pane if -F '#{||:#{@sidebar},#{||:#{pane_in_mode},#{mouse_any_flag}}}' 'send -M' 'paste-buffer -p'
bind -n M-b run-shell "~/.local/bin/tmux-sidebar toggle"
bind -n M-t run-shell "~/.local/bin/tmux-sidebar new #{q:pane_current_path}"
bind -n M-Down if -F '#{m:xterm.js*,#{client_termtype}}' 'send-keys M-Down' 'run-shell "~/.local/bin/tmux-sidebar nav next #{pane_id}"'
bind -n M-Up if -F '#{m:xterm.js*,#{client_termtype}}' 'send-keys M-Up' 'run-shell "~/.local/bin/tmux-sidebar nav prev #{pane_id}"'
set -g @resurrect-hook-post-restore-all '~/.local/bin/tmux-sidebar prune'
run-shell -b "~/.local/bin/tmux-sidebar sync"
```

## Comandos

- `tmux-sidebar sync`: cria a sidebar nas janelas que não têm (ou remove todas se desligada).
- `tmux-sidebar toggle`: liga/desliga (Alt+b).
- `tmux-sidebar new [dir]`: nova aba já com sidebar (Alt+t). Com a sidebar desligada, cria uma janela normal.
- `tmux-sidebar nav next|prev`: Alt+Down / Alt+Up. Anda pelos panes da janela e, depois do último (ou antes do primeiro), pela aba seguinte (ou anterior). Dá a volta nas pontas e nunca foca a sidebar. No terminal do VSCode (`xterm.js`) as duas teclas passam direto para o programa do pane.
- `tmux-sidebar prune`: fecha panes que o tmux-resurrect restaurou como shell com título "sidebar" e roda o `sync`.
- `tmux-sidebar wake`: redesenha na hora só as sidebars visíveis (janela ativa de uma sessão com cliente anexado).
- `tmux-sidebar run`: o loop de desenho, roda dentro do pane da sidebar.

## Hooks e mouse

- `window-linked` roda `sync` e `wake`: janela criada por `new-window`, `break-pane`, `move-window` ou `link-window` ganha sidebar.
- O `after-new-window` antigo não é mais preciso: o `window-linked` já cobre a janela nova.
- Não crie outro `set-hook -g window-linked`: ele substitui o primeiro. Use `set-hook -ga` para acrescentar.
- `MouseDown1Pane` e `MouseDown2Pane`: o clique na sidebar não a deixa ativa nem por um instante (o padrão do tmux faz `select-pane` antes).
- Sem esses binds a sidebar vira o pane ativo por um momento: o título do topo mostra "sidebar" e os hooks de pane disparam.
- Se a janela de uma sidebar mudar de sessão (`move-window`, `join-pane`), ela passa a listar as abas da sessão nova.
- O `prune` entra pelo `@resurrect-hook-post-restore-all`, então a sidebar restaurada como shell some sozinha.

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
- O lock do `sync` fica no mesmo lugar (`tmux-sidebar-<uid>.lock`). Se não abrir, o `sync` roda sem lock.
- O log tem no máximo 256 KB: passou disso, recomeça do zero.
- Se o terminal da sidebar sumir, ela encerra.

## Limites conhecidos

- Estado "erro" (vermelho) ainda não é detectado.
- Sem o hook do resurrect acima, rode `tmux-sidebar prune` depois de restaurar.
