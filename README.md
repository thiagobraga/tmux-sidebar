# tmux-sidebar

Tab sidebar for tmux, in the style of the VSCode terminal list.

- One sidebar per window, showing all tabs (windows) of the current session.
- A window with splits becomes a tree (`┌ ├ └`), one row per pane.
- Agent icon: `✳` Claude, `◆` opencode, `◎` Codex, `$` shell.
- Color: green = working, orange = asked for attention (bell), no color = normal.
- Mouse: click selects, middle click closes the pane, `+` creates a tab, scroll switches tabs (at most one every 0.15 s, so one touchpad gesture does not skip several).
- Double click on the empty area of the sidebar (blank row or below the list) also creates a tab.
- No fixed background color: works in light and dark themes.

## Install

```sh
ln -s /p/projects/tmux-sidebar/tmux-sidebar ~/.local/bin/tmux-sidebar
```

In `~/.tmux.conf`:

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
bind -n M-Down run-shell "~/.local/bin/tmux-sidebar nav next #{pane_id}"
bind -n M-Up run-shell "~/.local/bin/tmux-sidebar nav prev #{pane_id}"
set -g @resurrect-hook-post-restore-all '~/.local/bin/tmux-sidebar prune'
run-shell -b "~/.local/bin/tmux-sidebar sync"
```

## Commands

- `tmux-sidebar sync`: creates the sidebar in the windows that lack one (or removes them all if turned off).
- `tmux-sidebar toggle`: turns it on/off (Alt+b).
- `tmux-sidebar new [dir]`: new tab already with a sidebar (Alt+t). With the sidebar turned off, creates a normal window.
- `tmux-sidebar nav next|prev`: Alt+Down / Alt+Up. Walks through the panes of the window and, after the last one (or before the first), through the next (or previous) tab. Wraps around at the ends and never focuses the sidebar.
- `tmux-sidebar prune`: closes panes that tmux-resurrect restored as a shell titled "sidebar" and runs `sync`.
- `tmux-sidebar wake`: redraws at once only the visible sidebars (active window of a session with an attached client).
- `tmux-sidebar run`: the draw loop, runs inside the sidebar pane.

## Hooks and mouse

- `window-linked` runs `sync` and `wake`: a window created by `new-window`, `break-pane`, `move-window` or `link-window` gets a sidebar.
- The old `after-new-window` is no longer needed: `window-linked` already covers the new window.
- Do not create another `set-hook -g window-linked`: it replaces the first one. Use `set-hook -ga` to append.
- `MouseDown1Pane` and `MouseDown2Pane`: a click on the sidebar does not make it active even for an instant (the tmux default does `select-pane` first).
- Without these binds the sidebar becomes the active pane for a moment: the title at the top shows "sidebar" and the pane hooks fire.
- If a sidebar's window moves to another session (`move-window`, `join-pane`), it starts listing the tabs of the new session.
- `prune` comes in through `@resurrect-hook-post-restore-all`, so a sidebar restored as a shell goes away by itself.

## Redraw hooks

- The `wake` hooks above make the sidebar update at once, without waiting for the 1 s cycle.
- Visible = active window of a session that has an attached client. Only those are woken.
- A session without a client (detached) does not count: its sidebars stay idle until someone attaches.
- `client-attached` makes the sidebar redraw at once when you come back to the session.
- Do not use `pkill -WINCH` in the hooks: it wakes all sidebars, of all sessions.
- A visible sidebar updates every 1 s.
- When the tab list changes, the visible sidebar redraws the hidden ones of its session once, so a tab switch never shows an old list.
- A hidden sidebar does not list the panes: every ~5 s it only asks tmux whether it became visible again.
- Without the hooks everything still works, only with up to ~5 s of delay when going back to a window.

## Errors

- If the sidebar fails, it keeps running and writes the error to `$XDG_RUNTIME_DIR/tmux-sidebar.log` (or to the temp folder).
- The `sync` lock lives in the same place (`tmux-sidebar-<uid>.lock`). If it cannot be opened, `sync` runs without a lock.
- The log is at most 256 KB: past that, it starts over from scratch.
- If the sidebar's terminal goes away, it exits.

## Known limits

- The "error" state (red) is not detected yet.
- Without the resurrect hook above, run `tmux-sidebar prune` after restoring.
