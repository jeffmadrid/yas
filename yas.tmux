#!/usr/bin/env bash
# TPM entry point for yas: a workspace sidebar for tmux.

CURRENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

get_tmux_option() {
  local option="$1" default="$2" value
  value="$(tmux show-option -gqv "$option")"
  printf '%s' "${value:-$default}"
}

key="$(get_tmux_option @yas-key 'b')"

if [ -n "$key" ]; then
  toggle_script="$CURRENT_DIR/scripts/toggle.sh"
  quoted_script="$(printf '%q' "$toggle_script")"
  # Format expansion happens when the key is pressed, so the toggle targets
  # the pane and client where the binding was invoked.
  toggle_cmd="YAS_PANE='#{pane_id}' YAS_CLIENT='#{client_name}' ${quoted_script}"
  tmux bind-key "$key" run-shell "$toggle_cmd"
fi

# Persistent mode: keep a sidebar in every window of attached sessions.
auto="$(get_tmux_option @yas-auto 'off')"
auto_lower="$(printf '%s' "$auto" | tr '[:upper:]' '[:lower:]')"
auto_enabled=0
case "$auto_lower" in
  1|on|true|yes) auto_enabled=1 ;;
esac

sidebar_script="$CURRENT_DIR/scripts/sidebar.py"
quoted_sidebar="$(printf '%q' "$sidebar_script")"

auto_hooks=(
  "after-new-window[250]"
  "after-new-session[250]"
  "client-attached[250]"
  "client-session-changed[250]"
  "session-window-changed[250]"
  "after-select-window[250]"
)

# Always clear previous yas hooks first so reloads respect @yas-auto changes.
for hook in "${auto_hooks[@]}"; do
  tmux set-hook -gu "$hook" 2>/dev/null || true
done

if [ "$auto_enabled" = 1 ]; then
  for hook in "${auto_hooks[@]}"; do
    tmux set-hook -g "$hook" "run-shell -b '${quoted_sidebar} ensure #{window_id}'"
  done
  # Ensure existing windows in attached sessions get a sidebar after a reload.
  tmux run-shell -b "${quoted_sidebar} ensure-all"
fi

# tmux-resurrect integration: remember sidebar panes in the saved layout and
# turn restored sidebar panes back into live sidebars. Any existing
# resurrect hook is preserved and chained by the hook script.
resurrect_script="$CURRENT_DIR/scripts/resurrect.sh"
quoted_resurrect="$(printf '%q' "$resurrect_script")"

for kind in post-save-layout pre-restore-all post-restore-all; do
  hook_option="@resurrect-hook-$kind"
  user_hook_option="@yas-resurrect-user-hook-$kind"
  current_hook="$(tmux show-option -gqv "$hook_option" 2>/dev/null || true)"
  case "$current_hook" in
    *"scripts/resurrect.sh"*"$kind"*)
      ;;
    *)
      if [ -n "$current_hook" ]; then
        tmux set-option -g "$user_hook_option" "$current_hook"
      else
        tmux set-option -gu "$user_hook_option" 2>/dev/null || true
      fi
      ;;
  esac
  tmux set-option -g "$hook_option" "${quoted_resurrect} ${kind}"
done
