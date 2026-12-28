# Agent Instructions

`CLAUDE.md` is the single source of agent instructions for this repo. If `AGENTS.md`, `GEMINI.md` or `.github/copilot-instructions.md` are added, make them symlinks to it; never replace a symlink with a regular file.

## Project

tmux-sidebar is a tab sidebar for tmux, in the style of the VSCode terminal list. Python 3 and `tmux` 3.x, stdlib only: the entry script `tmux-sidebar` plus the package `sidebar/`. `README.md` is the user-facing doc and the source of truth for the recommended `tmux.conf` snippet.

## Live tmux

`~/.local/bin/tmux-sidebar` is a symlink to this checkout's script, so whatever is checked out here runs in the user's tmux.

- Short commands (`sync`, `wake`, `nav`, `new`) pick up a saved edit at once. Running sidebars keep the old process until restarted.
- While verifying, never run `kill-server`, `kill-session`, `sync`, `toggle` or `prune` against the default socket. Use `Server` from `tests/harness.py`.
- Restart the user's sidebars only when they ask, or report not seeing a change: `tmux-sidebar toggle` twice.
- The top status bar is `status-left`/`status-right` in `~/.tmux.conf`, outside this repo. Apply a change there with `tmux set`, not by sourcing the whole file.

## Rules

- **Report only your own work.** Never mention files or changes you did not make, in summaries, commit reports or questions. Check status with `git status --short -- <your paths>`.
- **Read before editing.** Inspect definitions, trace dataflows, check all callers before changing a signature. Keep searches and log output narrow.
- **First principles.** Understand the root requirement; state assumptions, ask when ambiguous. Simplest working solution, no premature abstraction.
- **Surgical changes.** Change only what the task needs. Mention unrelated problems, don't fix them.
- **No em dashes, no AI slop** in code, comments, docs, commits or chat. Use `-`. No filler, flattery, recaps, emojis or unsolicited next steps.
- **Keep docs current** when a change affects `README.md` or `CLAUDE.md`.

## Safety

- Never silently overwrite or delete user data. The script closes panes and windows (`prune`, middle click, the hover `x`): any new close path must be explicit, and must never close a pane that is not a sidebar or one the user clicked.
- A failure inside the sidebar must not kill it. The draw loop logs the error and keeps running.
- Runtime files (log, `sync` lock) live in `$XDG_RUNTIME_DIR` first, then the temp dir, with the uid in the name, private to the user.
- Never call `pkill -WINCH` or anything that wakes every sidebar. Use `tmux-sidebar wake`, which only touches visible ones. The one exception is `refresh_hidden`: the hidden sidebars of one session, once per tab list change.

## Commands

```bash
python3 -m unittest discover -s tests -p '*.py'          # full suite, about 90 s
python3 -m unittest tests.mouse.ClickRows -v             # one test class
python3 tests/reproduce.py                               # stale-frame and @sidebar races; exit 1 if a bug shows
SIDEBAR_SCRIPT=/path/to/old/tmux-sidebar python3 -m unittest discover -s tests -p '*.py'   # prove a test fails on the old code
```

## Architecture

- `tmux-sidebar`: entry only. Puts its own real directory on `sys.path`, star-imports the modules (tests read `mod.render`, `mod.snapshot` from it) and dispatches `run`, `sync`, `toggle`, `new`, `nav`, `wake`, `prune`.
- `sidebar/core.py`: `tmux()`, `opt()`, `is_sidebar()`, `is_visible()`, `runtime_path()`, `SEP`.
- `sidebar/ctl.py`: tmux orchestration behind the subcommands, except `run`.
- `sidebar/render.py`: `snapshot`/`render` (build the frame).
- `sidebar/loop.py`: `parse_input` (mouse and keys), `log_error`, `run` (the draw loop inside the sidebar pane).

Invariants:

- A sidebar is a pane marked `@sidebar=1`, or started with `tmux-sidebar run` (the mark is set after the pane exists). `is_sidebar()` is the only definition; do not duplicate it.
- `-F` fields are joined with `SEP` (`\x1f`) because titles and paths can hold spaces and `|`.
- Mouse row `y` maps to `rows_out[y - 1]`: every line `render` appends needs its `rows_out` entry, and adding or removing a line shifts the `y` values in the mouse tests and in `stale_trial`.
- Visible sidebar = active window of a session with an attached client. Only those redraw every 1 s; hidden ones probe visibility about every 5 s (`HIDDEN_PROBE`). `wake`, called from tmux hooks, redraws visible ones at once.
- Hooks and binds in the README snippet are part of the contract: a change that needs a new one is a README change too.

## Conventions

- No new dependency without asking.
- Everything is English: comments, docstrings, UI and test strings, identifiers, commits, PRs, Planner content and docs, whatever language the user writes in. Keep existing names such as `Concluído`.
- Comments only for what the code cannot say: a non-obvious why, an external tmux constraint, a race.
- No backwards-compat shims for removed code; delete cleanly.
- Validate at system boundaries (tmux output, terminal input). Tolerate a pane or window that vanishes between two tmux calls.
- Keep `tmux` calls few: one `list-panes` beats many small queries. The draw loop runs every second per visible sidebar.
- Hand-written code files, tests included, stay under 420 lines, aim for 300. Split a file when you touch it and it grows past that.

## Testing and verification

- Verify before claiming done: run the relevant tests, report failures and anything unverified. Never claim a test passed without running it.
- TDD for every behavior change: failing test, make it pass, refactor. Regression test for every bug fix.
- Removing a feature is not a behavior to test: delete its code and tests together.
- Tests live in `tests/<oneword>.py`, split by behavior, one `unittest.TestCase` class per behavior, built on `Base` or `Server` from `tests/harness.py`. No fixed sleeps to wait for a result; use `wait_until`.
- `Server(conf=True)` applies the README `tmux.conf` snippet; a change to it must keep `ClickBinding` and `WindowHooks` passing.
- PR evidence for visible changes: screenshots or videos of a sidebar on an isolated tmux server, attached with `gh pr edit <n> --body-file <file> --attach <path>` (`gh` 2.99.0 or later). Check the posted body renders every file once. On someone else's PR, ask first.

## Plans

Before a feature or non-trivial fix, write a plan: what changes from the user's side, a checklist of steps, and the files involved. Plans are never committed. A "card" or "task" the user mentions is a Planner card. Use the first option that applies:

1. **Planner MCP tools available:** the plan is a card in the collection named in `CLAUDE.local.md`. Set it to `Fazendo` when you start, tick subtasks as they finish, comment the evidence (tests run, commit, PR).
2. **No Planner:** open a draft PR first and put the plan in its description.
3. **Neither:** use plan mode or keep the checklist in the conversation, and get approval before coding.

## Git

- **Only your own work.** Stage by explicit path, never `git add -A`, `git add .` or `git commit -a`. If a file you must commit already had changes you did not make, ask first.
- Shortcuts mean the work of the current task only: `gcm`, `gcms`, `gcmsg`, `gc` or `commit` commit; `gcmp`, `gcmsgp`, `gcm e p`, `gcp` or `commit and push` commit and push; `gp` pushes.
- Conventional Commits: `type(scope): summary`, lowercase imperative. Small commits per logical change.
- Branches `type/short-kebab-slug`, same convention for PR titles.
- **Where to work.** Trivial change (docs, comments, config) on a clean tree: branch from `origin/main` in the main checkout. Anything else, or a dirty tree: a worktree in `.worktrees/<slug>` and a draft PR. A worktree is not live in tmux until merged.
- **Dirty tree.** Never stash, reset or discard changes you did not make.
- **Finish the PR.** Once verified and the evidence is attached, run `gh pr ready <n>` without asking. Keep it a draft only when a check failed or could not run, or the user asked, and say why.
- **Merge** only on an explicit request ("PR accepted", "PR aceito"): `gh pr merge <n> --merge`, pull `main`, remove the worktree and local branch, set the card to `Concluído`.
- Every commit body ends with the trailer for the model that wrote it, on the last line:
  - Claude Code: `Co-Authored-By: Claude <model> <noreply@anthropic.com>`
  - Codex: `Co-Authored-By: Codex <model> <codex@openai.com>`
  - Gemini: `Co-Authored-By: Gemini <model> <noreply@google.com>`
  - GitHub Copilot CLI: `Co-Authored-By: Copilot <model> <copilot@github.com>`
  - OpenCode: `Co-Authored-By: OpenCode <model> <noreply@opencode.ai>`
  - Antigravity: `Co-Authored-By: Antigravity <model> <noreply@antigravity.ai>`
