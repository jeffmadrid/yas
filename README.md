# yas — yet another sidebar for tmux

A persistent workspace sidebar for tmux: sessions, windows, panes, and live coding-agent status in one rail. Inspired by Herdr, Rex, and Orca.

> **Note:** This project is 100% vibe-coded — written by AI.

```
◆ dev             ~/dev/yas
───────────────────────────
pinned
★ 0 editor              dev
★ 0 omp                 work

sessions
▾ dev                    2w
                     ⎇ main
  ▾ 0 editor
    ● zsh
  ▾ 1 agents
      claude       ◆ claude
      Fixing failing tests
▸ work                   1w

agents
● claude                          dev
  Fixing failing tests

…

j/k ⏎ p pin h/l fold q hide
```

- Full-height sidebar pane on the left or right.
- Optional persistent mode (`@yas-auto on`): every window in every session gets its own sidebar automatically while open, including newly created windows. `q` closes all sidebars everywhere; `prefix + b` toggles all of them open or closed together.
- Tree of sessions → windows → panes: one focus marker (`●`) on the focused pane, zoom/bell flags, pane command. The header shows the tmux session name and focused pane's directory. Below each session row, a muted line right-aligned to the sidebar edge shows the git branch of its active window's active pane (`⎇ branch`); long names truncate with `…` and remain hover-scrollable, and non-repo sessions omit the line. Branch lines are not selectable and are skipped by keyboard/mouse navigation.
- Hovering the mouse over a truncated row scrolls its text horizontally once so the full label can be read, while right-aligned indicators and session context stay in place. Moving to another row or pressing a key resets it.
- Agent session names appear as an indented muted line directly below the pane row (or below a pinned window for its active pane) when the pane has `@yas_session` set. Session name lines are not selectable and are skipped by keyboard/mouse navigation, but can be found with `/`.
- Pinned windows live under a `pinned` heading at the top, above the `sessions` heading and full tree. Each pinned row right-aligns its session-name context (after any bell/zoom indicators) at the sidebar edge. When nothing is pinned, the section shows a muted `None`. Press `p` to pin/unpin the selected window (or the selected session's active window), or double-click a pane, window, or pinned row; `Enter` on a pinned row switches to that window/session. While a pinned row is selected, `J`/`K` reorder it among the pinned rows. Pins are shared across sidebars via `@yas-pinned`.
- Below the sessions tree, an `agents` section lists every pane with an agent badge: status glyph, agent label, and the tmux session name as context, with the agent session name on an indented muted line beneath the row when set. Rows are ordered by most recently visited pane: focusing or opening a pane moves it to the top, and untouched panes fall back to pane root process start time. Order is shared across sidebars via `@yas-agent-order`. Rows are selectable and behave like pane rows for navigation and actions; `Enter` jumps to the pane. When there are no agents, the section shows a muted `None`.
- Mutations act on the selected row: a session row on its session, a window or pinned row on its window, and a pane row on its pane. `x` asks for `y/N` confirmation in the footer; `X` skips it. `R` edits the name inline: sessions use tmux session names, windows use tmux window names, and panes store a custom `@yas_pane_name` pane option (clearing the name restores the running-command display). Killing a session’s last window also kills that session, and killing the window/session containing the sidebar closes it.
- `n` creates a new window at the end of the selected row’s session, using that context’s directory; `N` creates a detached session. Both use tmux’s normal naming, appear in the sidebar immediately, and leave focus in the sidebar so you can rename them right away; press `Enter` to navigate to them.
- `m` starts move mode from a pane, window, or pinned row. Navigate to a target and press `Enter`: a session row moves the source window to the end of that session, while a window or pinned row swaps the two windows. `Esc` cancels. Window IDs are preserved, so pins survive moves and swaps.
- `/` opens a live fuzzy filter over the whole snapshot, regardless of folded state. Each whitespace-separated term must match as a case-insensitive subsequence of what a row displays (agent session names, window index, pinned session context, and pane agent badge). Matching rows stay selectable; nonmatching ancestors appear dimmed as context. Arrow keys move through matches, `Enter` jumps to the match and closes the filter, and `Esc` restores the previous selection and scroll. While filtering, letters are query text rather than shortcuts.
- Live refresh and agent badges: auto-detected from the pane process tree, or set explicitly via pane options.
- Keyboard and mouse navigation. Jumping to a window or session keeps each window's sidebar in place in persistent mode, or moves the rail with you in manual mode.
- Pure standard library: tmux, Python 3, and curses. No daemon, no dependencies.
- Respects `NO_COLOR`.

## Requirements

- tmux 3.1+ (developed and tested on tmux 3.8a)
- Python 3.8+ (stdlib only)
- `bash`; macOS or Linux (`ps` process inspection)

## Install

### TPM

Add to `~/.tmux.conf`:

```tmux
set -g @plugin 'jeffmadrid/yas'
run '~/.tmux/plugins/tpm/tpm'
```

Press `prefix + I` to install, then `prefix + b` to toggle the sidebar.

### Local checkout

To run directly from a local checkout:

```tmux
run-shell '/path/to/yas/yas.tmux'
```

Replace `/path/to/yas` with your checkout path. Reload tmux config after adding it.

## Keys

The key binding is created when the plugin loads; reload tmux config after changing `@yas-key`.

| Key | Action |
| --- | --- |
| `prefix + b` | Toggle the sidebar (focuses it when opened; in persistent mode toggles all sidebars together) |
| `j` / `↓`, `k` / `↑` | Move selection |
| `PgDn`, `PgUp` | Move by one page |
| `g` / `Home`, `G` / `End` | First / last selectable row |
| `Enter` | Jump to the selected session, window, pinned window, pane, or agent |
| `h` / `←` | Collapse the row; or move to its parent |
| `l` / `→` | Expand the row; or move to its first child |
| `Space` | Fold / unfold the selected session or window |
| `p` | Pin / unpin the selected window (or its session's active window) |
| `J` / `K` | Move the selected pinned row down / up |
| `R` | Rename the selected session, window, or pane inline (`Enter` saves, `Esc` cancels) |
| `x` | Kill the selected session, window, pane, or agent's pane after `y/N` confirmation |
| `X` | Kill the selected session, window, pane, or agent's pane without confirmation |
| `n` | Create a window in the selected row’s session |
| `N` | Create a session |
| `m` | Move a window to a session, or swap it with another window |
| `/` | Fuzzy-filter sessions, windows, panes, and pinned rows |
| `r` | Refresh now |
| `q` / `Esc` / `Ctrl-C` | Hide sidebar(s) and restore the previous pane's focus; persistent mode hides all sidebars |
| Mouse click | Select and jump to a row (`set -g mouse on` required) |
| Mouse double-click | Pin / unpin the clicked pane/window (or pinned row) |

## Behavior

- The sidebar is a full-height pane in the current tmux window, sized to leave room for the main pane.
- Opening it remembers the pane you came from. `q` / `prefix + b` closes the sidebar and returns focus to that pane.
- **Manual mode (`@yas-auto off`, default):** `Enter` on a row in another window or session opens (or reuses) a sidebar in the target window, switches the client to it, focuses the target pane, and removes the old sidebar pane. The sidebar follows sidebar-driven navigation. Native tmux window switching leaves the sidebar in the window where it was opened.
- **Persistent mode (`@yas-auto on`):** hooks ensure every window in every session has a sidebar—on new windows/sessions, on client attach/session switch, on window selection, and for existing windows after a reload. Each window keeps its own sidebar; navigating with `Enter` switches window/session and focuses the target pane without closing the old window's sidebar.
- Persistent mode is global: closing with `q` / `prefix + b` removes sidebars from every session/window and sets `@yas_closed=1` so hooks and new windows stay closed; `prefix + b` again opens sidebars in every session/window and clears the flag. The closed state persists across config reloads. Detached sessions are included.
- If a window has at least 33 columns, the sidebar opens there; otherwise it is skipped and toggling shows `yas: window too narrow for sidebar`. The sidebar width is clamped to leave at least 20 columns for the main pane plus the border.
- When a full-height pane touches the sidebar edge, the sidebar splits that pane directly, so only the adjacent pane shrinks and the other panes keep their widths. For layouts without such a pane, the pre-open window layout is saved and restored on close if dimensions and panes are unchanged. Repeated toggling does not drift pane widths.
- Every session and window is expanded by default, including sessions/windows created while the sidebar is open. Folding with `h` / `l` / `Space` still works per sidebar instance and survives refreshes until that sidebar is reopened.
- Section headings (`pinned`, `sessions`), the blank separator line, and the `None` placeholder are not selectable; `j`/`k`/`g`/`G`/paging and mouse selection skip them. Pinned rows appear in pin order and disappear automatically if their window closes.
- The selection highlight is only drawn while the sidebar pane has focus in an attached, active window. Focusing another pane removes the highlight but preserves the selected row, which is highlighted again when the sidebar regains focus. Persistent sidebars in unfocused windows therefore show no cursor.
- A single accent `●` marks the focused pane (the active non-sidebar pane in the sidebar's own window); the focused session/window path is styled accent, and no other session, window, or pane carries a purple marker.
- Opening the sidebar in a zoomed window unzooms the window so the rail is visible.
- While a sidebar is open, the window's `automatic-rename-format` is wrapped so focusing the rail keeps the current window name; focusing the main pane still auto-renames normally. The original format is restored when the sidebar closes.
- If the last non-sidebar pane in a window exits, the sidebar detects the orphaned window and closes itself.

## Options

Set these in `~/.tmux.conf` before the plugin line (or with `tmux set -g`):

| Option | Default | Description |
| --- | --- | --- |
| `@yas-key` | `b` | Prefix-table key that toggles the sidebar. Applied when the plugin loads. |
| `@yas-width` | `27` | Sidebar width in columns. Clamped to `[12, window_width - 21]`. |
| `@yas-position` | `left` | `left` or `right`. |
| `@yas-refresh` | `1` | Refresh interval in seconds, clamped to `[0.2, 60]`. Invalid values use the default. |
| `@yas-branch-refresh` | `5` | Background git branch poll interval in seconds, clamped to `[1, 60]`. Invalid values use the default. |
| `@yas-agents` | empty | Comma-separated extra executable/script names to treat as agents. |
| `@yas-auto` | `off` | `on` keeps a sidebar in every window of every session automatically while open (persistent mode). Reload tmux config after changing. |
| `@yas-pinned` | empty | Comma-separated window IDs shown in the pinned section; managed by `p`. Stale IDs are pruned automatically. |
| `@yas-agent-order` | empty | Comma-separated pane IDs in most-recently-visited-first order, managed automatically for the agents section. Stale IDs are pruned automatically. |

Example:

```tmux
set -g @yas-auto on
set -g @yas-width 36
set -g @yas-position left
set -g @yas-refresh 1
set -g @yas-agents 'my-agent,local-llm'
```

## tmux-resurrect

If `tmux-resurrect` is installed, yas restores saved sidebar panes as live sidebars instead of leaving them as normal shells. Loading `yas.tmux` installs `post-save-layout`, `pre-restore-all`, and `post-restore-all` hooks; existing `@resurrect-hook-*` commands are preserved and chained. Set custom resurrect hooks before the plugin line so yas can capture them.

On save, yas appends `yas_sidebar` and `yas_state` lines to the resurrect state file. On restore, it respawns the matching panes with the sidebar command, restores their return pane, client, rename guard, and persistent open/closed state, and suppresses auto-open hooks during restoration so restored windows do not get duplicate sidebars.

## Agent status

Each poll inspects the process tree rooted at the pane's PID (`ps`) and matches the executable or script basename against known coding agents:

`claude`, `codex`, `aider`, `gemini`, `opencode`, `omp`, `cursor-agent`, `cursor`, `amp`, `goose`, `crush`, `droid`, `qwen`, `copilot`, `cline`, `hermes`, `openclaw`, `codebuff`, `continue`, `roo`, plus anything in `@yas-agents`.

Node/Python/shell interpreter wrappers are handled (for example `node /usr/local/bin/claude` or `python3 /usr/local/bin/aider`); unrelated arguments such as `rg claude` do not count. Agent badges are shown on pane rows and in the agents section, not rolled up onto session, window, or pinned rows.

Auto-detection only supplies the `running` badge (`◆`). To show `working`, `waiting`, `done`, `error`, or `idle`, the agent needs hooks or a wrapper that calls `yas-status` (or set the pane options directly).

| Glyph | Status | Color | Meaning |
| --- | --- | --- | --- |
| `●` | `working` | green | Agent is working |
| `◐` | `waiting` | yellow | Agent needs input / is blocked |
| `✓` | `done` | blue | Agent finished |
| `✗` | `error` | red | Agent failed |
| `◆` | `running` | cyan | Detected agent with no explicit status (the default for auto-detected agents) |
| `○` | `idle` | dim | Idle |

### Explicit status

Set pane options directly, or use the helper script (which targets `$TMUX_PANE`):

```bash
~/.tmux/plugins/yas/scripts/yas-status <working|waiting|done|error|idle|running> [agent]
~/.tmux/plugins/yas/scripts/yas-status clear
```

- `@yas_agent` overrides the badge label.
- `@yas_status` selects the status/glyph. Second argument to `yas-status` sets `@yas_agent`.
- `clear` unsets `@yas_status`; `@yas_agent` remains set.
- Pane options persist until overwritten, cleared, or the pane closes, so clear/reset them from an exit hook if needed.

Manual tmux commands:

```tmux
set -p @yas_agent claude
set -p @yas_status waiting
```

### Agent session name

Set the agent's session name (for example its conversation or task name) via the `@yas_session` pane option. Use the helper (targets `$TMUX_PANE`) or set the option directly:

```bash
~/.tmux/plugins/yas/scripts/yas-session "Fix failing tests"
~/.tmux/plugins/yas/scripts/yas-session clear
```

```tmux
set -p @yas_session "Fix failing tests"
set -pu -t %1 @yas_session
```

If `@yas_session` is unset, agent panes fall back to tmux's `pane_title` (their terminal title), stripping common agent prefixes such as `OC | ` and `π > `. Non-agent panes ignore pane titles.

The session name appears as an indented line below its pane row in the sessions tree, below its pinned window when that pane is the window's active pane, and below its row in the agents section. The agents section lists all agent panes ordered by most recently opened pane, using each pane root process's start time from `ps`.

### Claude Code hook example

Hooks inherit `TMUX_PANE` when Claude Code runs inside the tmux pane. Adjust the path and hook events as needed:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "$HOME/.tmux/plugins/yas/scripts/yas-status working claude"
          }
        ]
      }
    ],
    "Notification": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "$HOME/.tmux/plugins/yas/scripts/yas-status waiting claude"
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "$HOME/.tmux/plugins/yas/scripts/yas-status done claude"
          }
        ]
      }
    ]
  }
}
```

## Files

- `yas.tmux` — TPM entry point; binds `@yas-key`, passes the invoking pane/client via tmux formats, and installs/removes the persistent-mode hooks when `@yas-auto` is on.
- `scripts/toggle.sh` — finds Python 3 and runs the toggle command.
- `scripts/sidebar.py` — tmux pane management, toggle/move/ensure logic, resurrect integration, and the curses UI.
- `scripts/model.py` — pure parsing, process/agent detection, tree building, and row rendering.
- `scripts/gitbranch.py` — asynchronous git branch lookup and background poller used for session rows.
- `scripts/resurrect.sh` — launcher for tmux-resurrect hook commands.
- `scripts/yas-status` — helper for setting per-pane agent/status options.
- `scripts/yas-session` — helper for setting or clearing per-pane agent session names.
- `tests/test_model.py` — standard-library unit tests for fuzzy filtering, pinned reordering, pane names, session branches, agent session names, agents ordering, process times, and prompt scrolling (`python3 -m unittest discover -s tests`).
- `tests/test_gitbranch.py` — unit tests for branch lookup, timeouts, and polling cache behavior.

Each running sidebar runs one `tmux list-panes`, one `show-options` read for `@yas-pinned`, and one `ps` per refresh interval. Sidebars in the active window also run a lightweight `display-message` focus probe every ~200ms. Git branches for all session rows are resolved off the UI thread by a daemon worker that polls each unique session directory on `@yas-branch-refresh`, using HEAD-only git commands with a timeout; results are cached per directory and never block drawing. In persistent mode each window has its own sidebar process, so memory/CPU scales with the number of open windows and branch polling scales with sidebars × unique session directories.

## Notes and limitations

- Sidebars are per-window panes. In persistent mode, open/closed is global across all sessions and windows; in manual mode, native tmux window switching leaves the sidebar where it was opened.
- Tested on macOS with tmux 3.8a. Linux uses the same tmux/ps interfaces with a GNU `ps` fallback.
- To remove: set `@yas-auto off` and reload once (this clears yas hooks), then delete the plugin line and reload again. Toggle open sidebars off with `prefix + b` first if desired.
