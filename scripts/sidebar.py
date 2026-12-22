#!/usr/bin/env python3
"""yas: a persistent left-side workspace sidebar for tmux.

Two entry points:
  sidebar.py toggle   open/close the sidebar in the current window
  sidebar.py ui       run the sidebar TUI inside its tmux pane
"""

from __future__ import annotations

import argparse
import curses
import fcntl
import hashlib
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

SCRIPT_PATH = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT_PATH.parent))

import gitbranch  # noqa: E402
import model  # noqa: E402

MIN_SIDEBAR_WIDTH = 12
MIN_MAIN_WIDTH = 20

TRUTHY = ("1", "on", "true", "yes")

HOVER_START_DELAY = 0.7
HOVER_SCROLL_INTERVAL = 0.16
HOVER_END_DELAY = 1.2
MOUSE_MOTION_ON = b"\x1b[?1003h"
MOUSE_MOTION_OFF = b"\x1b[?1003l"


def write_terminal(data: bytes) -> None:
    try:
        os.write(sys.stdout.fileno(), data)
    except (OSError, ValueError, AttributeError):
        pass


class TmuxError(RuntimeError):
    pass


def tmux(args: Sequence[object]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["tmux", *[str(a) for a in args]],
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:  # tmux binary missing
        raise TmuxError("tmux not found") from exc


def tmux_out(args: Sequence[object]) -> str:
    result = tmux(args)
    if result.returncode != 0:
        message = result.stderr.strip() or "tmux command failed"
        raise TmuxError(message)
    return result.stdout


def tmux_ok(args: Sequence[object]) -> bool:
    return tmux(args).returncode == 0


def notify(message: str) -> None:
    print(message, file=sys.stderr)
    tmux(["display-message", "-d", "2500", message])


def tmux_server_key() -> str:
    env = os.environ.get("TMUX", "")
    if env:
        return env.split(",", 1)[0]
    result = tmux(["display-message", "-p", "#{socket_path}"])
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return "default"


@contextmanager
def window_lock(window_id: str):
    """Serialize sidebar creation for a window across hook/toggle processes."""
    server = hashlib.sha1(tmux_server_key().encode()).hexdigest()[:12]
    name = f"yas-{os.getuid()}-{server}-{window_id.lstrip('@')}.lock"
    path = Path(tempfile.gettempdir()) / name
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


@dataclass
class Config:
    width: int = 27
    position: str = "left"
    refresh: float = 1.0
    extra_agents: tuple[str, ...] = ()
    auto: bool = False
    branch_refresh: float = 5.0

    @classmethod
    def load(cls) -> "Config":
        def option(name: str) -> str:
            result = tmux(["show-options", "-gqv", name])
            return result.stdout.strip() if result.returncode == 0 else ""

        try:
            width = int(option("@yas-width") or 27)
        except ValueError:
            width = 27
        width = max(MIN_SIDEBAR_WIDTH, min(width, 200))

        position = option("@yas-position").lower()
        if position not in ("left", "right"):
            position = "left"

        try:
            refresh = float(option("@yas-refresh") or 1.0)
        except ValueError:
            refresh = 1.0
        refresh = max(0.2, min(refresh, 60.0))

        raw_agents = option("@yas-agents")
        extra_agents = tuple(
            name.strip().lower() for name in raw_agents.split(",") if name.strip()
        )
        auto = option("@yas-auto").strip().lower() in TRUTHY

        try:
            branch_refresh = float(option("@yas-branch-refresh") or 5.0)
        except ValueError:
            branch_refresh = 5.0
        branch_refresh = max(1.0, min(branch_refresh, 60.0))

        return cls(
            width=width,
            position=position,
            refresh=refresh,
            extra_agents=extra_agents,
            auto=auto,
            branch_refresh=branch_refresh,
        )


# ---------------------------------------------------------------------------
# Tmux queries
# ---------------------------------------------------------------------------


def resolve_pane_context() -> tuple[str, str, str] | None:
    """Return (pane_id, window_id, session_id) for the invoking pane."""
    candidates: list[str] = []
    for env_name in ("YAS_PANE", "TMUX_PANE"):
        value = os.environ.get(env_name, "").strip()
        if value:
            candidates.append(value)
    candidates.append("")
    fmt = model.SEP.join(["#{pane_id}", "#{window_id}", "#{session_id}"])
    for candidate in candidates:
        args: list[str] = ["display-message", "-p"]
        if candidate:
            args.extend(["-t", candidate])
        args.append(fmt)
        result = tmux(args)
        if result.returncode != 0:
            continue
        parts = result.stdout.rstrip("\n").split(model.SEP, 2)
        if len(parts) == 3 and parts[0].startswith("%"):
            return parts[0], parts[1], parts[2]
    return None


def list_panes_for_window(window_id: str) -> list[tuple[str, str, str, str, str]]:
    """Return (pane_id, pane_active, window_id, @yas_sidebar, @yas_return_pane)."""
    fmt = model.SEP.join(
        ["#{pane_id}", "#{pane_active}", "#{window_id}", "#{@yas_sidebar}", "#{@yas_return_pane}"]
    )
    result = tmux(["list-panes", "-t", window_id, "-F", fmt])
    if result.returncode != 0:
        return []
    entries: list[tuple[str, str, str, str, str]] = []
    for line in result.stdout.splitlines():
        parts = line.split(model.SEP, 4)
        if len(parts) >= 5:
            entries.append((parts[0], parts[1], parts[2], parts[3], parts[4]))
    return entries


def fetch_process_table() -> dict[int, model.Proc]:
    for args in (
        ["ps", "-axo", "pid=,ppid=,etime=,args="],
        ["ps", "-eo", "pid=,ppid=,etime=,args="],
    ):
        try:
            result = subprocess.run(args, capture_output=True, text=True)
        except OSError:
            continue
        if result.returncode == 0 and result.stdout.strip():
            return model.parse_process_table(result.stdout)
    return {}


def fetch_snapshot(cfg: Config) -> model.Snapshot:
    fmt = model.SEP.join("#{" + field + "}" for field in model.PANE_FIELDS)
    output = tmux_out(["list-panes", "-a", "-F", fmt])
    panes = model.parse_panes_output(output)
    procs = fetch_process_table()
    model.detect_agents(panes, procs, cfg.extra_agents)
    model.assign_pane_ages(panes, procs)
    return model.build_snapshot(panes)


def sidebar_pane_command() -> str:
    return "exec " + shlex.join([sys.executable, str(SCRIPT_PATH), "ui"])


LAYOUT_OPTIONS = (
    "@yas_prev_layout",
    "@yas_prev_width",
    "@yas_prev_height",
    "@yas_prev_panes",
)


def list_pane_geometry(window_id: str) -> list[tuple[str, int, int, int, int, bool]]:
    fmt = model.SEP.join(
        [
            "#{pane_id}",
            "#{pane_left}",
            "#{pane_top}",
            "#{pane_width}",
            "#{pane_height}",
            "#{@yas_sidebar}",
        ]
    )
    result = tmux(["list-panes", "-t", window_id, "-F", fmt])
    if result.returncode != 0:
        return []
    panes: list[tuple[str, int, int, int, int, bool]] = []
    for line in result.stdout.splitlines():
        parts = line.split(model.SEP, 5)
        if len(parts) < 6:
            continue
        try:
            left = int(parts[1])
            top = int(parts[2])
            width = int(parts[3])
            height = int(parts[4])
        except ValueError:
            continue
        panes.append((parts[0], left, top, width, height, parts[5] in TRUTHY))
    return panes


def find_full_height_edge_pane(
    window_id: str,
    window_width: int,
    window_height: int,
    position: str,
    sidebar_width: int,
) -> str | None:
    """Find a pane at the sidebar edge that spans the full window height.

    Splitting that pane directly avoids tmux's full-window proportional resize,
    which otherwise shrinks every pane and lets widths drift across toggles.
    """
    for pane_id, left, top, pane_width, pane_height, is_sidebar in list_pane_geometry(
        window_id
    ):
        if is_sidebar or top != 0 or pane_height != window_height:
            continue
        touches_edge = (
            left == 0
            if position == "left"
            else left + pane_width == window_width
        )
        if not touches_edge:
            continue
        if pane_width < sidebar_width + 1 + MIN_MAIN_WIDTH:
            continue
        return pane_id
    return None


def clear_saved_layout(window_id: str) -> None:
    for option in LAYOUT_OPTIONS:
        tmux(["set-option", "-wu", "-t", window_id, option])


def save_layout_state(
    window_id: str,
    layout: str,
    width: int,
    height: int,
    pane_ids: set[str],
) -> None:
    tmux(["set-option", "-w", "-t", window_id, "@yas_prev_layout", layout])
    tmux(["set-option", "-w", "-t", window_id, "@yas_prev_width", str(width)])
    tmux(["set-option", "-w", "-t", window_id, "@yas_prev_height", str(height)])
    tmux(
        [
            "set-option",
            "-w",
            "-t",
            window_id,
            "@yas_prev_panes",
            ",".join(sorted(pane_ids)),
        ]
    )


def read_saved_layout(
    window_id: str,
) -> tuple[str, str, str, set[str]] | None:
    layout = tmux(
        ["show-options", "-wqv", "-t", window_id, "@yas_prev_layout"]
    )
    if layout.returncode != 0:
        return None
    layout_value = layout.stdout.rstrip("\n")
    if not layout_value:
        return None
    width = tmux(
        ["show-options", "-wqv", "-t", window_id, "@yas_prev_width"]
    )
    height = tmux(
        ["show-options", "-wqv", "-t", window_id, "@yas_prev_height"]
    )
    panes = tmux(
        ["show-options", "-wqv", "-t", window_id, "@yas_prev_panes"]
    )
    if width.returncode != 0 or height.returncode != 0 or panes.returncode != 0:
        return None
    pane_ids = {pane_id for pane_id in panes.stdout.strip().split(",") if pane_id}
    return (
        layout_value,
        width.stdout.strip(),
        height.stdout.strip(),
        pane_ids,
    )


def restore_saved_layout(
    window_id: str, saved: tuple[str, str, str, set[str]]
) -> None:
    layout, saved_width, saved_height, saved_panes = saved
    dims = tmux(
        [
            "display-message",
            "-p",
            "-t",
            window_id,
            model.SEP.join(["#{window_width}", "#{window_height}"]),
        ]
    )
    if dims.returncode != 0:
        return
    parts = dims.stdout.rstrip("\n").split(model.SEP, 1)
    if len(parts) < 2:
        return
    if parts[0] != saved_width or parts[1] != saved_height:
        return
    current_panes = {entry[0] for entry in list_panes_for_window(window_id)}
    if current_panes != saved_panes:
        return
    tmux(["select-layout", "-t", window_id, layout])


def remove_sidebar_pane(sidebar_pane: str, window_id: str) -> None:
    saved = read_saved_layout(window_id)
    clear_saved_layout(window_id)
    restore_rename_format(window_id)
    tmux(["kill-pane", "-t", sidebar_pane])
    if saved is not None:
        restore_saved_layout(window_id, saved)


def open_sidebar(
    window_id: str,
    *,
    cfg: Config,
    return_pane: str | None = None,
    target: str | None = None,
    client: str | None = None,
) -> str | None:
    """Spawn a sidebar pane in window_id; returns the new pane id or None."""
    probe = target or window_id
    fmt = model.SEP.join(
        [
            "#{window_id}",
            "#{window_width}",
            "#{window_zoomed_flag}",
            "#{pane_current_path}",
            "#{automatic-rename}",
        ]
    )
    result = tmux(["display-message", "-p", "-t", probe, fmt])
    if result.returncode != 0:
        return None
    parts = result.stdout.rstrip("\n").split(model.SEP, 4)
    if len(parts) < 5:
        return None
    probe_window, width_value, zoomed, cwd, auto_rename = parts[:5]
    try:
        window_width = int(width_value)
    except ValueError:
        return None
    if window_width <= 0:
        return None
    # Keep at least MIN_MAIN_WIDTH columns for the main pane plus one border cell.
    available = window_width - MIN_MAIN_WIDTH - 1
    width = min(cfg.width, available)
    if width < MIN_SIDEBAR_WIDTH:
        return None
    if zoomed == "1":
        tmux(["resize-pane", "-Z", "-t", probe_window])
    height_result = tmux(
        ["display-message", "-p", "-t", probe_window, "#{window_height}"]
    )
    if height_result.returncode != 0:
        return None
    try:
        window_height = int(height_result.stdout.strip())
    except ValueError:
        return None
    geometry = list_pane_geometry(probe_window)
    edge_target = find_full_height_edge_pane(
        probe_window,
        window_width,
        window_height,
        cfg.position,
        width,
    )
    use_edge_split = edge_target is not None
    previous_layout: tuple[str, int, int, set[str]] | None = None
    if not use_edge_split:
        layout_result = tmux(
            ["display-message", "-p", "-t", probe_window, "#{window_layout}"]
        )
        if layout_result.returncode == 0:
            previous_layout = (
                layout_result.stdout.rstrip("\n"),
                window_width,
                window_height,
                {
                    pane_id
                    for pane_id, _left, _top, _w, _h, is_sidebar in geometry
                    if not is_sidebar
                },
            )
    clear_saved_layout(probe_window)
    split_args: list[object] = [
        "split-window",
        "-t",
        edge_target if use_edge_split else (target or window_id),
        "-l",
        width,
        "-h",
    ]
    if cfg.position == "left":
        split_args.append("-b")
    if not use_edge_split:
        split_args.append("-f")
    split_args.extend(
        ["-d", "-P", "-F", "#{pane_id}", "-c", cwd, sidebar_pane_command()]
    )
    result = tmux(split_args)
    if result.returncode != 0:
        return None
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not lines or not lines[0].startswith("%"):
        return None
    new_pane = lines[0]
    tmux(["set-option", "-p", "-t", new_pane, "@yas_sidebar", "1"])
    if return_pane:
        tmux(["set-option", "-p", "-t", new_pane, "@yas_return_pane", return_pane])
    if client:
        tmux(["set-option", "-p", "-t", new_pane, "@yas_client", client])
    if previous_layout is not None:
        layout_value, saved_width, saved_height, pane_ids = previous_layout
        save_layout_state(
            probe_window,
            layout_value,
            saved_width,
            saved_height,
            pane_ids,
        )
    # Keep the window's name stable while the sidebar pane (whose command is
    # python) is focused, without stopping automatic-rename in the main pane.
    if auto_rename in TRUTHY:
        install_rename_guard(probe_window, new_pane)
    return new_pane


def default_rename_format() -> str:
    result = tmux(["show-options", "-gqv", "automatic-rename-format"])
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.rstrip("\n")
    return "#{?pane_in_mode,[tmux],#{pane_current_command}}#{?pane_dead,[dead],}"


def install_rename_guard(window_id: str, sidebar_pane: str) -> None:
    """Wrap automatic-rename-format so focusing the sidebar keeps the name.

    When the sidebar pane is active the format returns the current window name
    (no visible change); when the main pane is active the original format runs.
    """
    local = tmux(
        ["show-options", "-wqv", "-t", window_id, "automatic-rename-format"]
    )
    local_value = local.stdout.rstrip("\n") if local.returncode == 0 else ""
    if local_value:
        base = local_value
        tmux(["set-option", "-w", "-t", window_id, "@yas_rename_format_local", "1"])
        tmux(
            ["set-option", "-w", "-t", window_id, "@yas_rename_format_prev", local_value]
        )
    else:
        base = default_rename_format()
        tmux(["set-option", "-w", "-t", window_id, "@yas_rename_format_local", "0"])
        tmux(["set-option", "-wu", "-t", window_id, "@yas_rename_format_prev"])
    wrapped = "#{?#{==:#{pane_id}," + sidebar_pane + "},#{window_name}," + base + "}"
    tmux(["set-option", "-w", "-t", window_id, "automatic-rename-format", wrapped])


def restore_rename_format(window_id: str) -> None:
    local = tmux(
        ["show-options", "-wqv", "-t", window_id, "@yas_rename_format_local"]
    )
    if local.returncode != 0:
        return
    was_local = local.stdout.strip() == "1"
    prev = tmux(
        ["show-options", "-wqv", "-t", window_id, "@yas_rename_format_prev"]
    )
    if was_local and prev.returncode == 0:
        prev_value = prev.stdout[:-1] if prev.stdout.endswith("\n") else prev.stdout
        if prev_value:
            tmux(
                ["set-option", "-w", "-t", window_id, "automatic-rename-format", prev_value]
            )
        else:
            tmux(["set-option", "-wu", "-t", window_id, "automatic-rename-format"])
    else:
        tmux(["set-option", "-wu", "-t", window_id, "automatic-rename-format"])
    tmux(["set-option", "-wu", "-t", window_id, "@yas_rename_format_local"])
    tmux(["set-option", "-wu", "-t", window_id, "@yas_rename_format_prev"])


# ---------------------------------------------------------------------------
# Toggle command
# ---------------------------------------------------------------------------


def global_closed() -> bool:
    result = tmux(["show-options", "-gqv", "@yas_closed"])
    return result.returncode == 0 and result.stdout.strip().lower() in TRUTHY


def set_global_closed(closed: bool) -> None:
    tmux(["set-option", "-g", "@yas_closed", "1" if closed else "0"])


RESURRECT_RESTORING_OPTION = "@yas_restoring"


def is_restoring() -> bool:
    result = tmux(["show-options", "-gqv", RESURRECT_RESTORING_OPTION])
    return (
        result.returncode == 0
        and result.stdout.strip().lower() in TRUTHY
    )


def set_restoring(restoring: bool) -> None:
    if restoring:
        tmux(["set-option", "-g", RESURRECT_RESTORING_OPTION, "1"])
    else:
        tmux(["set-option", "-gu", RESURRECT_RESTORING_OPTION])


PINNED_OPTION = "@yas-pinned"


def read_pinned_ids() -> list[str]:
    result = tmux(["show-options", "-gqv", PINNED_OPTION])
    if result.returncode != 0:
        return []
    ids: list[str] = []
    seen: set[str] = set()
    for part in result.stdout.split(","):
        window_id = part.strip()
        if window_id.startswith("@") and window_id not in seen:
            seen.add(window_id)
            ids.append(window_id)
    return ids


def write_pinned_ids(ids: Sequence[str]) -> None:
    clean: list[str] = []
    seen: set[str] = set()
    for window_id in ids:
        window_id = str(window_id).strip()
        if window_id.startswith("@") and window_id not in seen:
            seen.add(window_id)
            clean.append(window_id)
    if clean:
        tmux(["set-option", "-g", PINNED_OPTION, ",".join(clean)])
    else:
        tmux(["set-option", "-gu", PINNED_OPTION])


AGENT_ORDER_OPTION = "@yas-agent-order"


def read_agent_order() -> list[str]:
    result = tmux(["show-options", "-gqv", AGENT_ORDER_OPTION])
    if result.returncode != 0:
        return []
    ids: list[str] = []
    seen: set[str] = set()
    for part in result.stdout.split(","):
        pane_id = part.strip()
        if pane_id.startswith("%") and pane_id not in seen:
            seen.add(pane_id)
            ids.append(pane_id)
    return ids


def write_agent_order(ids: Sequence[str]) -> None:
    clean: list[str] = []
    seen: set[str] = set()
    for pane_id in ids:
        pane_id = str(pane_id).strip()
        if pane_id.startswith("%") and pane_id not in seen:
            seen.add(pane_id)
            clean.append(pane_id)
    if clean:
        tmux(["set-option", "-g", AGENT_ORDER_OPTION, ",".join(clean)])
    else:
        tmux(["set-option", "-gu", AGENT_ORDER_OPTION])


def any_sidebar() -> bool:
    result = tmux(["list-panes", "-a", "-F", "#{@yas_sidebar}"])
    if result.returncode != 0:
        return False
    return any(
        line.strip().lower() in TRUTHY
        for line in result.stdout.splitlines()
        if line.strip()
    )


def cmd_toggle(cfg: Config) -> int:
    context = resolve_pane_context()
    if context is None:
        notify("yas: cannot determine current pane")
        return 1
    pane_id, window_id, _session_id = context
    if cfg.auto:
        return cmd_toggle_all(cfg, pane_id, window_id)
    with window_lock(window_id):
        entries = list_panes_for_window(window_id)
        if not entries:
            notify("yas: cannot list panes in current window")
            return 1
        sidebars = [entry for entry in entries if entry[3] in TRUTHY]
        if sidebars:
            visible_ids = {entry[0] for entry in entries if entry[3] not in TRUTHY}
            for sidebar_id, active, window, _flag, return_pane in sidebars:
                if active == "1" and return_pane in visible_ids:
                    tmux(["select-pane", "-t", return_pane])
                remove_sidebar_pane(sidebar_id, window)
            return 0
        client = os.environ.get("YAS_CLIENT", "").strip() or None
        new_pane = open_sidebar(
            window_id,
            cfg=cfg,
            return_pane=pane_id,
            target=pane_id,
            client=client,
        )
        if new_pane is None:
            notify("yas: window too narrow for sidebar")
            return 1
        tmux(["select-pane", "-t", new_pane])
        return 0


def cmd_toggle_all(cfg: Config, pane_id: str, window_id: str) -> int:
    """Persistent mode: toggle every sidebar in every session/window together."""
    if global_closed() or not any_sidebar():
        set_global_closed(False)
        client = os.environ.get("YAS_CLIENT", "").strip() or None
        result = tmux(["list-windows", "-a", "-F", "#{window_id}"])
        if result.returncode != 0:
            notify("yas: cannot list windows")
            return 1
        for line in result.stdout.splitlines():
            wid = line.strip()
            if not wid.startswith("@"):
                continue
            with window_lock(wid):
                ensure_window_locked(
                    cfg,
                    wid,
                    prefer_pane=pane_id if wid == window_id else None,
                    client=client if wid == window_id else None,
                )
        origin_sidebar = next(
            (
                entry[0]
                for entry in list_panes_for_window(window_id)
                if entry[3] in TRUTHY
            ),
            None,
        )
        if origin_sidebar is None:
            notify("yas: window too narrow for sidebar")
            return 1
        tmux(["select-pane", "-t", origin_sidebar])
        return 0
    set_global_closed(True)
    close_all_sidebars(window_id)
    return 0


def close_all_sidebars(origin_window_id: str | None = None) -> None:
    result = tmux(["list-windows", "-a", "-F", "#{window_id}"])
    if result.returncode != 0:
        return
    window_ids = [
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip().startswith("@")
    ]
    if origin_window_id:
        # Closing our own pane kills the process running this loop; do it last.
        window_ids.sort(key=lambda wid: wid == origin_window_id)
    for window_id in window_ids:
        with window_lock(window_id):
            entries = list_panes_for_window(window_id)
            if not entries:
                continue
            sidebars = [entry for entry in entries if entry[3] in TRUTHY]
            if not sidebars:
                # A sidebar process may have exited and closed its pane before
                # this sweep ran; restore/clean its saved fallback layout.
                saved = read_saved_layout(window_id)
                if saved is not None:
                    clear_saved_layout(window_id)
                    restore_saved_layout(window_id, saved)
                continue
            visible_ids = {entry[0] for entry in entries if entry[3] not in TRUTHY}
            for sidebar_id, active, window, _flag, return_pane in sidebars:
                if active == "1" and return_pane in visible_ids:
                    tmux(["select-pane", "-t", return_pane])
                remove_sidebar_pane(sidebar_id, window)


def cmd_close_all(cfg: Config) -> int:
    set_global_closed(True)
    close_all_sidebars()
    return 0


def ensure_window_locked(
    cfg: Config,
    window_id: str,
    *,
    prefer_pane: str | None = None,
    client: str | None = None,
) -> bool:
    """Create a sidebar in window_id if persistent mode is open and it is missing."""
    if global_closed() or is_restoring():
        return False
    entries = list_panes_for_window(window_id)
    if not entries:
        return False
    if any(entry[3] in TRUTHY for entry in entries):
        return False
    if prefer_pane and any(entry[0] == prefer_pane for entry in entries):
        target = prefer_pane
    else:
        target = next(
            (entry[0] for entry in entries if entry[1] == "1"), entries[0][0]
        )
    new_pane = open_sidebar(
        window_id,
        cfg=cfg,
        return_pane=target,
        target=target,
        client=client,
    )
    return new_pane is not None


def cmd_ensure(cfg: Config, window_id: str) -> int:
    if not cfg.auto or not window_id.startswith("@"):
        return 0
    with window_lock(window_id):
        ensure_window_locked(cfg, window_id)
    return 0


def cmd_ensure_all(cfg: Config) -> int:
    if not cfg.auto or global_closed() or is_restoring():
        return 0
    result = tmux(["list-windows", "-a", "-F", "#{window_id}"])
    if result.returncode != 0:
        return 0
    for line in result.stdout.splitlines():
        window_id = line.strip()
        if not window_id.startswith("@"):
            continue
        with window_lock(window_id):
            ensure_window_locked(cfg, window_id)
    return 0


# ---------------------------------------------------------------------------
# tmux-resurrect integration
# ---------------------------------------------------------------------------

RESURRECT_SIDEBAR_LINE = "yas_sidebar"
RESURRECT_STATE_LINE = "yas_state"
RESURRECT_PANE_FIELDS = (
    ("session_name", "#{session_name}"),
    ("window_id", "#{window_id}"),
    ("window_index", "#{window_index}"),
    ("pane_id", "#{pane_id}"),
    ("pane_index", "#{pane_index}"),
    ("pane_active", "#{pane_active}"),
    ("pane_current_path", "#{pane_current_path}"),
    ("automatic_rename", "#{automatic-rename}"),
    ("sidebar", "#{@yas_sidebar}"),
    ("return_pane", "#{@yas_return_pane}"),
    ("client", "#{@yas_client}"),
)


def is_truthy(value: str) -> bool:
    return value.strip().lower() in TRUTHY


def list_resurrect_panes() -> list[dict[str, str]]:
    fmt = model.SEP.join(code for _name, code in RESURRECT_PANE_FIELDS)
    result = tmux(["list-panes", "-a", "-F", fmt])
    if result.returncode != 0:
        return []
    names = [name for name, _code in RESURRECT_PANE_FIELDS]
    records: list[dict[str, str]] = []
    for line in result.stdout.splitlines():
        parts = line.split(model.SEP, len(names) - 1)
        if len(parts) < len(names):
            continue
        records.append(dict(zip(names, parts)))
    return records


def resurrect_dir() -> Path:
    result = tmux(["show-options", "-gqv", "@resurrect-dir"])
    raw = result.stdout.rstrip("\n") if result.returncode == 0 else ""
    if raw:
        raw = raw.replace("$HOME", os.environ.get("HOME", ""))
        raw = raw.replace("$HOSTNAME", socket.gethostname())
        return Path(os.path.expanduser(raw))
    home = os.environ.get("HOME") or str(Path.home())
    legacy = Path(home) / ".tmux" / "resurrect"
    if legacy.is_dir():
        return legacy
    data_home = os.environ.get("XDG_DATA_HOME")
    base = Path(data_home) if data_home else Path(home) / ".local" / "share"
    return base / "tmux" / "resurrect"


def resurrect_last_file() -> Path | None:
    last = resurrect_dir() / "last"
    try:
        target = last.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return target if target.is_file() else None


def resurrect_metadata_lines() -> list[str]:
    panes = list_resurrect_panes()
    by_id = {pane["pane_id"]: pane for pane in panes}
    lines: list[str] = []
    for pane in panes:
        if not is_truthy(pane["sidebar"]):
            continue
        entry: dict[str, str] = {
            "session": pane["session_name"],
            "window": pane["window_index"],
            "pane": pane["pane_index"],
        }
        return_pane = by_id.get(pane["return_pane"].strip())
        if (
            return_pane is not None
            and return_pane["window_id"] == pane["window_id"]
            and return_pane["pane_id"] != pane["pane_id"]
        ):
            entry["return_pane"] = return_pane["pane_index"]
        client = pane["client"].strip()
        if client:
            entry["client"] = client
        lines.append(
            RESURRECT_SIDEBAR_LINE
            + "\t"
            + json.dumps(entry, ensure_ascii=True)
        )
    lines.append(
        RESURRECT_STATE_LINE
        + "\t"
        + json.dumps({"closed": global_closed()}, ensure_ascii=True)
    )
    return lines


def update_resurrect_state_file(state_path: str) -> None:
    if not state_path:
        return
    path = Path(state_path)
    try:
        data = path.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        return
    prefixes = (
        RESURRECT_SIDEBAR_LINE + "\t",
        RESURRECT_STATE_LINE + "\t",
    )
    lines = [
        line for line in data.splitlines() if not line.startswith(prefixes)
    ]
    lines.extend(resurrect_metadata_lines())
    content = "\n".join(lines) + "\n"
    tmp = path.with_name(f".{path.name}.yas-{os.getpid()}.tmp")
    try:
        tmp.write_text(
            content, encoding="utf-8", errors="surrogateescape"
        )
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def read_resurrect_metadata(
    state_file: Path,
) -> tuple[list[dict[str, object]], dict[str, object] | None]:
    try:
        data = state_file.read_text(
            encoding="utf-8", errors="surrogateescape"
        )
    except OSError:
        return [], None
    sidebars: list[dict[str, object]] = []
    state: dict[str, object] | None = None
    for line in data.splitlines():
        if line.startswith(RESURRECT_SIDEBAR_LINE + "\t"):
            try:
                entry = json.loads(line.split("\t", 1)[1])
            except (IndexError, ValueError):
                continue
            if isinstance(entry, dict):
                sidebars.append(entry)
        elif line.startswith(RESURRECT_STATE_LINE + "\t"):
            try:
                raw = json.loads(line.split("\t", 1)[1])
            except (IndexError, ValueError):
                continue
            if isinstance(raw, dict):
                state = raw
    return sidebars, state


def convert_restored_sidebars(
    entries: Sequence[dict[str, object]],
) -> None:
    if not entries:
        return
    panes = list_resurrect_panes()
    if not panes:
        return
    by_key = {
        (pane["session_name"], pane["window_index"], pane["pane_index"]): pane
        for pane in panes
    }
    by_window: dict[str, list[dict[str, str]]] = {}
    for pane in panes:
        by_window.setdefault(pane["window_id"], []).append(pane)

    guarded_windows: set[str] = set()
    for entry in entries:
        key = (
            str(entry.get("session", "")),
            str(entry.get("window", "")),
            str(entry.get("pane", "")),
        )
        target = by_key.get(key)
        if target is None or is_truthy(target["sidebar"]):
            continue
        window_panes = by_window.get(target["window_id"], [])
        if any(is_truthy(pane["sidebar"]) for pane in window_panes):
            continue
        others = [
            pane
            for pane in window_panes
            if pane["pane_id"] != target["pane_id"]
        ]
        return_pane: dict[str, str] | None = None
        return_index = str(entry.get("return_pane", ""))
        if return_index:
            return_pane = next(
                (
                    pane
                    for pane in others
                    if pane["pane_index"] == return_index
                ),
                None,
            )
        if return_pane is None:
            return_pane = next(
                (pane for pane in others if pane["pane_active"] == "1"),
                None,
            )
        if return_pane is None and others:
            return_pane = others[0]
        cwd = (
            target["pane_current_path"]
            or os.environ.get("HOME")
            or str(Path.home())
        )
        respawn = tmux(
            [
                "respawn-pane",
                "-k",
                "-t",
                target["pane_id"],
                "-c",
                cwd,
                sidebar_pane_command(),
            ]
        )
        if respawn.returncode != 0:
            continue
        tmux(
            [
                "set-option",
                "-p",
                "-t",
                target["pane_id"],
                "@yas_sidebar",
                "1",
            ]
        )
        if return_pane is not None:
            tmux(
                [
                    "set-option",
                    "-p",
                    "-t",
                    target["pane_id"],
                    "@yas_return_pane",
                    return_pane["pane_id"],
                ]
            )
        client = str(entry.get("client", "")).strip()
        if client:
            tmux(
                [
                    "set-option",
                    "-p",
                    "-t",
                    target["pane_id"],
                    "@yas_client",
                    client,
                ]
            )
        target["sidebar"] = "1"
        if (
            target["window_id"] not in guarded_windows
            and is_truthy(target["automatic_rename"])
        ):
            install_rename_guard(
                target["window_id"], target["pane_id"]
            )
            guarded_windows.add(target["window_id"])


def restore_resurrect_state(cfg: Config) -> None:
    state_file = resurrect_last_file()
    if state_file is None:
        return
    entries, state = read_resurrect_metadata(state_file)
    closed: bool | None = None
    if state is not None and "closed" in state:
        closed = bool(state.get("closed"))
        set_global_closed(closed)
    if closed:
        close_all_sidebars()
        return
    convert_restored_sidebars(entries)


def run_stored_resurrect_hook(kind: str, args: Sequence[str]) -> None:
    option = "@yas-resurrect-user-hook-" + kind
    result = tmux(["show-options", "-gqv", option])
    if result.returncode != 0:
        return
    hook = result.stdout.rstrip("\n")
    if not hook.strip():
        return
    command = hook
    if args:
        command += " " + " ".join(shlex.quote(arg) for arg in args)
    try:
        subprocess.run(["bash", "-c", command, "_", *args])
    except OSError:
        pass


def cmd_resurrect_hook(
    cfg: Config, kind: str, args: Sequence[str]
) -> int:
    if kind == "post-save-layout":
        run_stored_resurrect_hook(kind, args)
        if args:
            update_resurrect_state_file(args[0])
        return 0
    if kind == "pre-restore-all":
        set_restoring(True)
        run_stored_resurrect_hook(kind, args)
        return 0
    if kind == "post-restore-all":
        try:
            restore_resurrect_state(cfg)
        finally:
            set_restoring(False)
        if cfg.auto and not global_closed():
            cmd_ensure_all(cfg)
        run_stored_resurrect_hook(kind, args)
        return 0
    return 0


def close_sidebar(pane_id: str, *, select_return: bool = True) -> None:
    """Close a sidebar pane, restoring its return pane when it is focused."""
    fmt = model.SEP.join(
        ["#{pane_active}", "#{window_id}", "#{@yas_return_pane}", "#{@yas_sidebar}"]
    )
    result = tmux(["display-message", "-p", "-t", pane_id, fmt])
    if result.returncode != 0:
        return
    parts = result.stdout.rstrip("\n").split(model.SEP, 3)
    if len(parts) < 4:
        return
    active, window_id, return_pane, is_sidebar = parts[:4]
    if is_sidebar not in TRUTHY:
        return  # never kill panes that are not ours
    if select_return and active == "1" and return_pane:
        visible = {
            entry[0]
            for entry in list_panes_for_window(window_id)
            if entry[3] not in TRUTHY
        }
        if return_pane in visible:
            tmux(["select-pane", "-t", return_pane])
    remove_sidebar_pane(pane_id, window_id)


def cmd_ui(cfg: Config) -> int:
    own_pane = os.environ.get("TMUX_PANE", "").strip()
    if not own_pane:
        print("yas: TMUX_PANE is not set", file=sys.stderr)
        return 1
    holder: dict[str, "SidebarApp"] = {}

    def run(stdscr: curses.window) -> None:
        app = SidebarApp(stdscr, cfg)
        holder["app"] = app
        app.run()

    try:
        curses.wrapper(run)
    except KeyboardInterrupt:
        pass
    app = holder.get("app")
    if app is None:
        return 0
    if app.action == "hide":
        if cfg.auto:
            set_global_closed(True)
            try:
                helper = subprocess.Popen(
                    [sys.executable, str(SCRIPT_PATH), "close-all"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                helper.wait()
            except OSError:
                close_all_sidebars()
        else:
            close_sidebar(own_pane, select_return=True)
    elif app.action in ("quit", "move"):
        close_sidebar(own_pane, select_return=(app.action == "quit"))
    return 0


# ---------------------------------------------------------------------------
# Curses UI
# ---------------------------------------------------------------------------


@dataclass
class Target:
    kind: str  # "session" | "window" | "pane"
    session_id: str
    window_id: str = ""
    pane_id: str = ""


class SidebarApp:
    def __init__(self, stdscr: curses.window, cfg: Config) -> None:
        self.stdscr = stdscr
        self.cfg = cfg
        self.home = os.environ.get("HOME") or str(Path.home())
        self.own_pane = os.environ.get("TMUX_PANE", "").strip()
        self.snapshot: model.Snapshot | None = None
        self.rows: list[model.Row] = []
        self.expanded_sessions: set[str] = set()
        self.expanded_windows: set[str] = set()
        self.known_sessions: set[str] = set()
        self.known_windows: set[str] = set()
        self.pinned: list[str] = []
        self.agent_order: list[str] = []
        self.known_active_panes: dict[str, str] = {}
        self.known_focused_panes: dict[str, str] = {}
        self.activity_initialized = False
        self.initialized = False
        self.selected_key: str | None = None
        self.selected_index = 0
        self.scroll = 0
        self.focused = False
        self.window_active = False
        self.last_refresh = 0.0
        self.error = ""
        self.action: str | None = None
        self.own_client = ""
        self.pairs: dict[str, int] = {}
        self.use_color = False
        self.last_click_time = 0.0
        self.last_click_row = -1
        self.hover_key: str | None = None
        self.hover_scroll = 0
        self.hover_started = 0.0
        self.hover_done = False
        self.mode = "normal"  # normal | confirm | rename | move | filter
        self.target: Target | None = None
        self.rename_text = ""
        self.rename_cursor = 0
        self.rename_original = ""
        self.rename_select_key: str | None = None
        self.filter_query = ""
        self.filter_cursor = 0
        self.filter_prev_key: str | None = None
        self.filter_prev_scroll = 0
        self.move_source_window = ""
        self.session_paths: dict[str, str] = {}
        self.branch_poller = gitbranch.BranchPoller(cfg.branch_refresh)

        try:
            curses.curs_set(0)
        except curses.error:
            pass
        try:
            curses.set_escdelay(25)
        except (AttributeError, curses.error):
            pass
        self.stdscr.keypad(True)
        self.init_colors()
        try:
            curses.mousemask(
                curses.BUTTON1_CLICKED
                | curses.BUTTON1_PRESSED
                | curses.BUTTON1_DOUBLE_CLICKED
                | getattr(curses, "REPORT_MOUSE_POSITION", 0),
            )
        except (AttributeError, curses.error):
            pass
        write_terminal(MOUSE_MOTION_ON)
        self.fetch_own_client()

    # -- setup ------------------------------------------------------------

    def init_colors(self) -> None:
        if "NO_COLOR" in os.environ:
            return
        try:
            if not curses.has_colors():
                return
            curses.start_color()
            try:
                curses.use_default_colors()
                background = -1
            except curses.error:
                background = curses.COLOR_BLACK
            color_map = {
                "accent": curses.COLOR_MAGENTA,
                "working": curses.COLOR_GREEN,
                "waiting": curses.COLOR_YELLOW,
                "done": curses.COLOR_BLUE,
                "error": curses.COLOR_RED,
                "running": curses.COLOR_CYAN,
                "idle": curses.COLOR_WHITE,
            }
            for pair_id, (name, fg) in enumerate(color_map.items(), start=1):
                curses.init_pair(pair_id, fg, background)
                self.pairs[name] = curses.color_pair(pair_id)
            self.use_color = True
        except curses.error:
            self.use_color = False

    def fetch_own_client(self) -> None:
        if not self.own_pane:
            return
        result = tmux(["show-options", "-pv", "-t", self.own_pane, "@yas_client"])
        if result.returncode == 0:
            self.own_client = result.stdout.strip()

    def style_attr(self, style: str, selected: bool = False) -> int:
        attr = 0
        if style in ("accent", "bold", "working", "waiting", "done", "error", "running"):
            attr |= curses.A_BOLD
        if style in ("muted", "idle") and not selected:
            attr |= curses.A_DIM
        if self.use_color and style in self.pairs:
            attr |= self.pairs[style]
        if selected:
            attr |= curses.A_REVERSE
        return attr

    # -- state ------------------------------------------------------------

    def load(self) -> None:
        snapshot = fetch_snapshot(self.cfg)
        self.snapshot = snapshot
        own = snapshot.panes.get(self.own_pane)
        if own is None:
            self.action = "quit"
            return
        own_window = snapshot.windows.get(own.window_id)
        if own_window is not None and not model.visible_panes(own_window):
            self.action = "quit"
            return
        self.focused = bool(
            own.active and own.window_active and own.session_attached
        )
        self.window_active = bool(own.window_active and own.session_attached)
        session_ids = {session.id for session in snapshot.sessions}
        window_ids = {
            window.id for session in snapshot.sessions for window in session.windows
        }
        if not self.initialized:
            self.expanded_sessions, self.expanded_windows = model.initial_expansion(
                snapshot
            )
            self.initialized = True
        else:
            # New sessions/windows appear expanded; explicitly folded ones keep
            # their collapsed state because they are already known.
            self.expanded_sessions.update(session_ids - self.known_sessions)
            self.expanded_windows.update(window_ids - self.known_windows)
        self.expanded_sessions &= session_ids
        self.expanded_windows &= window_ids
        self.known_sessions = session_ids
        self.known_windows = window_ids
        raw_pinned = read_pinned_ids()
        pinned = [window_id for window_id in raw_pinned if window_id in snapshot.windows]
        if pinned != raw_pinned:
            write_pinned_ids(pinned)
        self.pinned = pinned
        self.session_paths = {
            session.id: model.session_directory(session)
            for session in snapshot.sessions
        }
        self.branch_poller.set_targets(
            path for path in self.session_paths.values() if path
        )
        self.update_agent_order_from_snapshot(snapshot)
        self.rebuild_rows()

    def update_agent_order(
        self,
        bump_ids: Sequence[str],
        valid_ids: set[str] | None = None,
    ) -> None:
        with window_lock("state"):
            order = read_agent_order()
            if valid_ids is not None:
                valid = set(valid_ids) | set(bump_ids)
                order = [pid for pid in order if pid in valid]
            before = list(order)
            for pane_id in bump_ids:
                order = model.bump_pane_order(order, pane_id)
            if order != before:
                write_agent_order(order)
        self.agent_order = order

    def update_agent_order_from_snapshot(self, snapshot: model.Snapshot) -> None:
        valid_ids = {
            pane_id
            for pane_id, pane in snapshot.panes.items()
            if not pane.sidebar
        }
        active_by_window: dict[str, str] = {}
        for window in snapshot.windows.values():
            pane = model.active_pane_for_window(window)
            if pane is not None and not pane.sidebar:
                active_by_window[window.id] = pane.id
        focused_by_session: dict[str, str] = {}
        for session in snapshot.sessions:
            if not session.attached:
                continue
            window = next((w for w in session.windows if w.active), None)
            if window is None:
                continue
            pane = model.active_pane_for_window(window)
            if pane is not None and not pane.sidebar:
                focused_by_session[session.id] = pane.id

        bumps: list[str] = []
        if not self.activity_initialized:
            own = snapshot.panes.get(self.own_pane)
            own_session = own.session_id if own is not None else ""
            for session_id in sorted(
                focused_by_session, key=lambda sid: sid == own_session
            ):
                bumps.append(focused_by_session[session_id])
            self.activity_initialized = True
        else:
            for window_id, pane_id in active_by_window.items():
                if self.known_active_panes.get(window_id) != pane_id:
                    bumps.append(pane_id)
            for session_id, pane_id in focused_by_session.items():
                if self.known_focused_panes.get(session_id) != pane_id:
                    bumps.append(pane_id)

        self.known_active_panes = active_by_window
        self.known_focused_panes = focused_by_session

        clean_bumps: list[str] = []
        for pane_id in bumps:
            if not pane_id or pane_id == self.own_pane:
                continue
            pane = snapshot.panes.get(pane_id)
            if pane is None or pane.sidebar:
                continue
            if pane_id in clean_bumps:
                clean_bumps.remove(pane_id)
            clean_bumps.append(pane_id)
        stale = any(pid not in valid_ids for pid in self.agent_order)
        if clean_bumps or stale:
            self.update_agent_order(clean_bumps, valid_ids)

    def record_pane_visit(
        self,
        pane_id: str,
        snapshot: model.Snapshot | None = None,
    ) -> None:
        snap = snapshot or self.snapshot
        if snap is None:
            return
        pane = snap.panes.get(pane_id)
        if pane is None or pane.sidebar:
            return
        valid_ids = {
            pid for pid, p in snap.panes.items() if not p.sidebar
        }
        self.update_agent_order([pane_id], valid_ids)

    def refresh_focus(self) -> None:
        if not self.own_pane:
            return
        result = tmux(
            [
                "display-message",
                "-p",
                "-t",
                self.own_pane,
                "#{pane_active}#{window_active}#{session_attached}",
            ]
        )
        if result.returncode != 0:
            return
        state = result.stdout.strip()
        if len(state) < 3:
            return
        visible = state[1] == "1" and state[2] == "1"
        self.focused = visible and state[0] == "1"
        self.window_active = visible

    def rebuild_rows(self) -> None:
        if self.snapshot is None:
            self.rows = []
            return
        own = self.snapshot.panes.get(self.own_pane)
        own_session_id = None
        own_window_id = None
        if own is not None:
            own_window = self.snapshot.windows.get(own.window_id)
            own_window_id = own.window_id
            own_session_id = own_window.session_id if own_window else None
        session_branches = {
            session_id: self.branch_poller.branch_for(path)
            for session_id, path in self.session_paths.items()
            if path
        }
        if self.mode == "filter":
            all_sessions, all_windows = model.initial_expansion(self.snapshot)
            base = model.build_rows(
                self.snapshot,
                all_sessions,
                all_windows,
                own_session_id=own_session_id,
                own_window_id=own_window_id,
                home=self.home,
                pinned_ids=self.pinned,
                session_branches=session_branches,
                pane_order=self.agent_order,
            )
            self.rows = model.filter_rows(base, self.filter_query)
            self.sync_filter_selection()
            return
        self.rows = model.build_rows(
            self.snapshot,
            self.expanded_sessions,
            self.expanded_windows,
            own_session_id=own_session_id,
            own_window_id=own_window_id,
            home=self.home,
            pinned_ids=self.pinned,
            session_branches=session_branches,
            pane_order=self.agent_order,
        )
        self.sync_selection(default_window_id=own_window_id, default_session_id=own_session_id)

    def sync_filter_selection(self) -> None:
        if not self.rows:
            self.selected_index = 0
            self.selected_key = None
            self.scroll = 0
            return
        preferred = self.selected_key
        first: int | None = None
        for index, row in enumerate(self.rows):
            if not model.is_selectable(row):
                continue
            if first is None:
                first = index
            if row.key == preferred:
                self.selected_index = index
                return
        if first is None:
            self.selected_index = 0
            self.selected_key = None
            return
        self.selected_index = first
        self.selected_key = self.rows[first].key

    def find_selectable(self, target: int, direction: int = 1) -> int | None:
        if not self.rows:
            return None
        target = max(0, min(target, len(self.rows) - 1))
        direction = 1 if direction >= 0 else -1
        for step in (direction, -direction):
            index = target
            while 0 <= index < len(self.rows):
                if model.is_selectable(self.rows[index]):
                    return index
                index += step
        return None

    def sync_selection(
        self,
        *,
        default_window_id: str | None = None,
        default_session_id: str | None = None,
    ) -> None:
        if not self.rows:
            self.selected_index = 0
            self.selected_key = None
            self.scroll = 0
            return
        for index, row in enumerate(self.rows):
            if row.key == self.selected_key:
                self.selected_index = index
                return
        if self.selected_key is None:
            if default_window_id is not None:
                window_key = f"w:{default_window_id}"
                for index, row in enumerate(self.rows):
                    if row.key != window_key:
                        continue
                    for child in range(index + 1, len(self.rows)):
                        if self.rows[child].depth <= row.depth:
                            break
                        if self.rows[child].kind == "pane" and self.rows[child].active:
                            self.selected_index = child
                            self.selected_key = self.rows[child].key
                            return
                    self.selected_index = index
                    self.selected_key = window_key
                    return
            if default_session_id is not None:
                session_key = f"s:{default_session_id}"
                for index, row in enumerate(self.rows):
                    if row.key == session_key:
                        self.selected_index = index
                        self.selected_key = session_key
                        return
            self.selected_index = 0
        else:
            self.selected_index = max(0, min(self.selected_index, len(self.rows) - 1))
        index = self.find_selectable(self.selected_index, 1)
        if index is None:
            index = self.find_selectable(len(self.rows) - 1, -1)
        if index is None:
            self.selected_index = 0
            self.selected_key = None
            return
        self.selected_index = index
        self.selected_key = self.rows[index].key

    def select_index(self, index: int) -> None:
        if not self.rows:
            return
        target = self.find_selectable(index, 1)
        if target is None:
            target = self.find_selectable(len(self.rows) - 1, -1)
        if target is None:
            return
        self.selected_index = target
        self.selected_key = self.rows[target].key

    def move_selection(self, delta: int) -> None:
        if not self.rows or delta == 0:
            return
        if (
            0 <= self.selected_index < len(self.rows)
            and model.is_selectable(self.rows[self.selected_index])
        ):
            start = self.selected_index
        else:
            start = self.find_selectable(
                self.selected_index, 1 if delta > 0 else -1
            )
            if start is None:
                return
        target = max(0, min(start + delta, len(self.rows) - 1))
        selection = self.find_selectable(target, 1 if delta > 0 else -1)
        if selection is None:
            return
        self.selected_index = selection
        self.selected_key = self.rows[selection].key

    def page_size(self) -> int:
        try:
            height, _ = self.stdscr.getmaxyx()
        except curses.error:
            return 1
        footer = 1 if height >= 6 else 0
        return max(1, height - 2 - footer)

    def selected_row(self) -> model.Row | None:
        if not self.rows:
            return None
        if 0 <= self.selected_index < len(self.rows):
            return self.rows[self.selected_index]
        return None

    # -- folding ----------------------------------------------------------

    def toggle_fold(self) -> None:
        row = self.selected_row()
        if row is None:
            return
        if row.kind == "session":
            if row.expanded:
                self.expanded_sessions.discard(row.session_id)
            else:
                self.expanded_sessions.add(row.session_id)
            self.rebuild_rows()
        elif row.kind == "window" and row.window_id:
            if row.expanded:
                self.expanded_windows.discard(row.window_id)
            else:
                self.expanded_windows.add(row.window_id)
            self.rebuild_rows()

    def expand_or_child(self) -> None:
        row = self.selected_row()
        if row is None:
            return
        if row.expandable and not row.expanded:
            if row.kind == "session":
                self.expanded_sessions.add(row.session_id)
            elif row.kind == "window" and row.window_id:
                self.expanded_windows.add(row.window_id)
            self.rebuild_rows()
            return
        child = model.child_row_index(self.rows, self.selected_index)
        if child is not None:
            self.select_index(child)

    def collapse_or_parent(self) -> None:
        row = self.selected_row()
        if row is None:
            return
        if row.expandable and row.expanded:
            if row.kind == "session":
                self.expanded_sessions.discard(row.session_id)
            elif row.kind == "window" and row.window_id:
                self.expanded_windows.discard(row.window_id)
            self.rebuild_rows()
            return
        parent = model.parent_row_index(self.rows, self.selected_index)
        if parent is not None:
            self.select_index(parent)

    # -- navigation -------------------------------------------------------

    def pick_client(self, own_session: str) -> str | None:
        fmt = model.SEP.join(["#{client_name}", "#{client_session}", "#{client_activity}"])
        result = tmux(["list-clients", "-F", fmt])
        if result.returncode != 0:
            return self.own_client or None
        clients: list[tuple[str, str, int]] = []
        for line in result.stdout.splitlines():
            parts = line.split(model.SEP, 2)
            if len(parts) >= 3:
                try:
                    activity = int(parts[2])
                except ValueError:
                    activity = 0
                clients.append((parts[0], parts[1], activity))
        by_name = {name: session for name, session, _ in clients}
        if (
            self.own_client
            and self.own_client in by_name
            and by_name[self.own_client] == own_session
        ):
            return self.own_client
        attached = [
            (activity, name)
            for name, session, activity in clients
            if session == own_session
        ]
        if attached:
            return max(attached)[1]
        if self.own_client and self.own_client in by_name:
            return self.own_client
        return None

    def activate_selected(self) -> None:
        row = self.selected_row()
        if row is None:
            return
        try:
            fresh = fetch_snapshot(self.cfg)
        except TmuxError as exc:
            self.error = str(exc)
            return
        own = fresh.panes.get(self.own_pane)
        if own is None:
            self.action = "quit"
            return
        own_window = fresh.windows.get(own.window_id)
        own_session_id = own_window.session_id if own_window else own.session_id
        own_session_name = own.session_name

        target_window: model.Window | None = None
        target_pane: model.Pane | None = None
        if row.kind == "session":
            windows = sorted(
                (w for w in fresh.windows.values() if w.session_id == row.session_id),
                key=lambda w: (w.index, w.id),
            )
            if not windows:
                return
            target_window = next((w for w in windows if w.active), windows[0])
            target_pane = model.active_pane_for_window(target_window)
        elif row.kind in ("window", "pinned"):
            target_window = fresh.windows.get(row.window_id or "")
            if target_window is not None:
                target_pane = model.active_pane_for_window(target_window)
        else:
            target_pane = fresh.panes.get(row.pane_id or "")
            if target_pane is not None:
                if target_pane.sidebar:
                    return
                target_window = fresh.windows.get(target_pane.window_id)
        if target_window is None or target_pane is None:
            return

        if target_window.id == own.window_id:
            result = tmux(["select-pane", "-t", target_pane.id])
            if result.returncode != 0:
                self.error = result.stderr.strip() or "failed to select pane"
            else:
                self.error = ""
                self.record_pane_visit(target_pane.id, fresh)
                self.last_refresh = 0.0
            return

        client = self.pick_client(own_session_name)
        existing_sidebar = next(iter(model.sidebar_panes(target_window)), None)
        if existing_sidebar is None:
            if self.cfg.auto:
                with window_lock(target_window.id):
                    ensure_window_locked(
                        self.cfg,
                        target_window.id,
                        prefer_pane=target_pane.id,
                        client=client,
                    )
            else:
                open_sidebar(
                    target_window.id,
                    cfg=self.cfg,
                    return_pane=target_pane.id,
                    target=target_pane.id,
                    client=client,
                )
        elif target_window.zoomed:
            tmux(["resize-pane", "-Z", "-t", target_window.id])

        select_window = tmux(["select-window", "-t", target_window.id])
        if select_window.returncode != 0:
            self.error = select_window.stderr.strip() or "failed to select window"
            return
        if target_window.session_id != own_session_id and client:
            tmux(["switch-client", "-c", client, "-t", target_window.session_id])
        select_pane = tmux(["select-pane", "-t", target_pane.id])
        if select_pane.returncode != 0:
            self.error = select_pane.stderr.strip() or "failed to select pane"
        else:
            self.error = ""
            self.record_pane_visit(target_pane.id, fresh)
        if self.cfg.auto:
            # Persistent mode: every window keeps its own sidebar. Leave this
            # window's sidebar in place and let the target window use its own.
            return
        # Manual mode: the sidebar moved to the target window; close this old pane.
        self.action = "move"

    def toggle_pin(self) -> None:
        row = self.selected_row()
        if row is None or self.snapshot is None:
            return
        target = row.window_id
        if target is None and row.kind == "session":
            session = next(
                (s for s in self.snapshot.sessions if s.id == row.session_id),
                None,
            )
            if session is not None and session.windows:
                active = [w for w in session.windows if w.active]
                target = (active[0] if active else session.windows[0]).id
        if not target:
            return
        pinned = list(self.pinned)
        if target in pinned:
            pinned.remove(target)
        else:
            pinned.append(target)
        valid = set(self.snapshot.windows)
        pinned = [window_id for window_id in pinned if window_id in valid]
        write_pinned_ids(pinned)
        self.pinned = pinned
        self.rebuild_rows()

    # -- mutation and search actions -------------------------------------

    def target_for_row(self, row: model.Row | None) -> Target | None:
        if row is None or not model.is_selectable(row):
            return None
        if row.kind == "session":
            return Target(kind="session", session_id=row.session_id)
        if row.kind in ("window", "pinned") and row.window_id:
            return Target(
                kind="window",
                session_id=row.session_id,
                window_id=row.window_id,
            )
        if row.kind in ("pane", "agent") and row.pane_id and row.window_id:
            return Target(
                kind="pane",
                session_id=row.session_id,
                window_id=row.window_id,
                pane_id=row.pane_id,
            )
        return None

    def select_key(self, key: str | None) -> bool:
        if key is None:
            return False
        for index, row in enumerate(self.rows):
            if row.key == key and model.is_selectable(row):
                self.selected_index = index
                self.selected_key = key
                return True
        return False

    def open_confirm_kill(self) -> None:
        row = self.selected_row()
        target = self.target_for_row(row)
        if target is None:
            return
        self.target = target
        self.mode = "confirm"
        self.error = ""

    def execute_kill(self, target: Target | None = None) -> None:
        target = target or self.target
        if target is None:
            return
        if target.kind == "session":
            args = ["kill-session", "-t", target.session_id]
        elif target.kind == "window":
            args = ["kill-window", "-t", target.window_id]
        else:
            args = ["kill-pane", "-t", target.pane_id]
        result = tmux(args)
        self.mode = "normal"
        self.target = None
        if result.returncode != 0:
            self.error = result.stderr.strip() or f"failed to kill {target.kind}"
            return
        self.error = ""
        self.last_refresh = 0.0
        self.selected_key = None
        self.selected_index = 0

    def handle_confirm_key(self, ch: int) -> None:
        if ch in (ord("y"), ord("Y"), curses.KEY_ENTER, 10, 13):
            self.execute_kill()
        else:
            self.mode = "normal"
            self.target = None

    def open_rename(self) -> None:
        row = self.selected_row()
        target = self.target_for_row(row)
        if target is None or row is None:
            return
        if target.kind == "pane":
            pane = self.snapshot.panes.get(target.pane_id) if self.snapshot else None
            name = model.pane_display_title(pane) if pane is not None else row.title
        else:
            name = row.title
        self.target = target
        self.rename_select_key = row.key
        self.rename_text = name
        self.rename_original = name
        self.rename_cursor = len(name)
        self.mode = "rename"
        self.error = ""

    def handle_rename_key(self, ch: int) -> None:
        if ch in (27, 3):
            self.mode = "normal"
            self.target = None
            return
        if ch in (curses.KEY_ENTER, 10, 13):
            self.commit_rename()
            return
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            if self.rename_cursor > 0:
                pos = self.rename_cursor
                self.rename_text = self.rename_text[: pos - 1] + self.rename_text[pos:]
                self.rename_cursor -= 1
            return
        if ch == curses.KEY_DC:
            pos = self.rename_cursor
            self.rename_text = self.rename_text[:pos] + self.rename_text[pos + 1 :]
            return
        if ch == curses.KEY_LEFT:
            self.rename_cursor = max(0, self.rename_cursor - 1)
            return
        if ch == curses.KEY_RIGHT:
            self.rename_cursor = min(len(self.rename_text), self.rename_cursor + 1)
            return
        if ch == curses.KEY_HOME:
            self.rename_cursor = 0
            return
        if ch == curses.KEY_END:
            self.rename_cursor = len(self.rename_text)
            return
        if ch == 21:  # Ctrl-U
            self.rename_text = self.rename_text[self.rename_cursor :]
            self.rename_cursor = 0
            return
        if 32 <= ch < 127:
            pos = self.rename_cursor
            self.rename_text = (
                self.rename_text[:pos] + chr(ch) + self.rename_text[pos:]
            )
            self.rename_cursor += 1

    def commit_rename(self) -> None:
        target = self.target
        if target is None:
            self.mode = "normal"
            return
        name = self.rename_text.strip()
        if not name and target.kind != "pane":
            self.error = "name cannot be empty"
            return
        if name == self.rename_original:
            self.mode = "normal"
            self.target = None
            self.error = ""
            return
        if target.kind == "session":
            result = tmux(["rename-session", "-t", target.session_id, name])
        elif target.kind == "window":
            result = tmux(["rename-window", "-t", target.window_id, name])
        elif name:
            result = tmux(
                [
                    "set-option",
                    "-p",
                    "-t",
                    target.pane_id,
                    "@yas_pane_name",
                    name,
                ]
            )
        else:
            result = tmux(
                [
                    "set-option",
                    "-p",
                    "-u",
                    "-t",
                    target.pane_id,
                    "@yas_pane_name",
                ]
            )
        if result.returncode != 0:
            self.error = result.stderr.strip() or f"failed to rename {target.kind}"
            return
        self.mode = "normal"
        self.target = None
        self.error = ""
        self.selected_key = self.rename_select_key
        self.last_refresh = 0.0

    def _own_window(self) -> model.Window | None:
        if self.snapshot is None:
            return None
        own = self.snapshot.panes.get(self.own_pane)
        if own is None:
            return None
        return self.snapshot.windows.get(own.window_id)

    def _context_cwd(self, row: model.Row | None) -> str:
        if self.snapshot is None:
            return ""
        if row is not None and row.kind == "pane" and row.pane_id:
            pane = self.snapshot.panes.get(row.pane_id)
            return pane.cwd if pane is not None else ""
        window: model.Window | None = None
        if row is not None and row.window_id:
            window = self.snapshot.windows.get(row.window_id)
        elif row is not None and row.kind == "session":
            session = next(
                (s for s in self.snapshot.sessions if s.id == row.session_id),
                None,
            )
            if session is not None and session.windows:
                active = [w for w in session.windows if w.active]
                window = active[0] if active else session.windows[0]
        if window is None:
            window = self._own_window()
        if window is None:
            return ""
        pane = model.active_pane_for_window(window)
        return pane.cwd if pane is not None else ""

    def create_window(self) -> None:
        if self.snapshot is None:
            return
        row = self.selected_row()
        session_id = row.session_id if row is not None and row.session_id else ""
        if not session_id:
            own_window = self._own_window()
            session_id = own_window.session_id if own_window is not None else ""
        if not session_id:
            return
        cwd = self._context_cwd(row)
        args: list[object] = [
            "new-window",
            "-d",
            "-P",
            "-F",
            "#{window_id}",
            "-t",
            session_id,
        ]
        if cwd:
            args.extend(["-c", cwd])
        result = tmux(args)
        if result.returncode != 0:
            self.error = result.stderr.strip() or "failed to create window"
            return
        window_id = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
        if not window_id:
            self.error = "failed to create window"
            return
        self.error = ""
        self.expanded_sessions.add(session_id)
        self.expanded_windows.add(window_id)
        self.selected_key = f"w:{window_id}"
        self.last_refresh = 0.0

    def create_session(self) -> None:
        if self.snapshot is None:
            return
        cwd = self._context_cwd(self.selected_row())
        args: list[object] = [
            "new-session",
            "-d",
            "-P",
            "-F",
            "#{session_id}",
        ]
        if cwd:
            args.extend(["-c", cwd])
        result = tmux(args)
        if result.returncode != 0:
            self.error = result.stderr.strip() or "failed to create session"
            return
        session_id = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
        if not session_id:
            self.error = "failed to create session"
            return
        self.error = ""
        self.expanded_sessions.add(session_id)
        self.selected_key = f"s:{session_id}"
        self.last_refresh = 0.0

    def open_move(self) -> None:
        row = self.selected_row()
        if row is None or not row.window_id:
            self.error = "select a window to move"
            return
        self.move_source_window = row.window_id
        self.mode = "move"
        self.error = ""

    def handle_move_key(self, ch: int) -> None:
        if ch in (27, 3, ord("q")):
            self.mode = "normal"
            return
        if ch in (curses.KEY_ENTER, 10, 13):
            self.commit_move()
        elif ch in (curses.KEY_UP, ord("k")):
            self.move_selection(-1)
        elif ch in (curses.KEY_DOWN, ord("j")):
            self.move_selection(1)
        elif ch == curses.KEY_PPAGE:
            self.move_selection(-self.page_size())
        elif ch == curses.KEY_NPAGE:
            self.move_selection(self.page_size())
        elif ch in (curses.KEY_HOME, ord("g")):
            self.select_index(0)
        elif ch in (curses.KEY_END, ord("G")):
            self.select_index(len(self.rows) - 1)

    def commit_move(self) -> None:
        row = self.selected_row()
        try:
            fresh = fetch_snapshot(self.cfg)
        except TmuxError as exc:
            self.error = str(exc)
            self.mode = "normal"
            return
        source = fresh.windows.get(self.move_source_window)
        if source is None:
            self.error = "source window no longer exists"
            self.mode = "normal"
            return
        if row is None:
            self.mode = "normal"
            return
        target_session = ""
        if row.kind == "session":
            target_session = row.session_id
            if target_session == source.session_id:
                self.mode = "normal"
                return
            session_windows = [
                w for w in fresh.windows.values() if w.session_id == target_session
            ]
            if not session_windows:
                self.error = "target session no longer exists"
                self.mode = "normal"
                return
            next_index = max(w.index for w in session_windows) + 1
            result = tmux(
                [
                    "move-window",
                    "-s",
                    source.id,
                    "-t",
                    f"{target_session}:{next_index}",
                ]
            )
        elif row.kind in ("window", "pinned") and row.window_id:
            target_window = fresh.windows.get(row.window_id)
            if target_window is None:
                self.error = "target window no longer exists"
                self.mode = "normal"
                return
            if target_window.id == source.id:
                self.mode = "normal"
                return
            target_session = target_window.session_id
            result = tmux(
                ["swap-window", "-d", "-s", source.id, "-t", target_window.id]
            )
        else:
            self.error = "move: pick a session or window"
            return
        if result.returncode != 0:
            self.error = result.stderr.strip() or "failed to move window"
            self.mode = "normal"
            return
        self.mode = "normal"
        self.error = ""
        self.expanded_sessions.add(source.session_id)
        self.expanded_sessions.add(target_session)
        self.expanded_windows.add(source.id)
        self.selected_key = f"w:{source.id}"
        self.last_refresh = 0.0

    def reorder_pin(self, delta: int) -> None:
        row = self.selected_row()
        if row is None or row.kind != "pinned" or not row.window_id:
            return
        visible = [
            r.window_id
            for r in self.rows
            if r.kind == "pinned" and r.window_id
        ]
        reordered = model.reorder_pinned_ids(
            self.pinned, visible, row.window_id, delta
        )
        if reordered == self.pinned:
            return
        write_pinned_ids(reordered)
        self.pinned = reordered
        self.rebuild_rows()

    def open_filter(self) -> None:
        self.filter_prev_key = self.selected_key
        self.filter_prev_scroll = self.scroll
        self.filter_query = ""
        self.filter_cursor = 0
        self.error = ""
        self.mode = "filter"
        self.rebuild_rows()

    def cancel_filter(self) -> None:
        previous_key = self.filter_prev_key
        previous_scroll = self.filter_prev_scroll
        self.mode = "normal"
        self.filter_query = ""
        self.filter_cursor = 0
        self.selected_key = previous_key
        self.rebuild_rows()
        self.scroll = previous_scroll

    def accept_filter(self) -> None:
        row = self.selected_row()
        if row is None or not model.is_selectable(row):
            return
        target_key = row.key
        if row.session_id:
            self.expanded_sessions.add(row.session_id)
        if row.window_id:
            self.expanded_windows.add(row.window_id)
        self.mode = "normal"
        self.filter_query = ""
        self.filter_cursor = 0
        self.selected_key = target_key
        self.rebuild_rows()
        if self.select_key(target_key):
            self.activate_selected()

    def handle_filter_key(self, ch: int) -> None:
        if ch in (27, 3):
            self.cancel_filter()
            return
        if ch in (curses.KEY_ENTER, 10, 13):
            self.accept_filter()
            return
        if ch in (curses.KEY_UP,):
            self.move_selection(-1)
            return
        if ch in (curses.KEY_DOWN,):
            self.move_selection(1)
            return
        if ch == curses.KEY_PPAGE:
            self.move_selection(-self.page_size())
            return
        if ch == curses.KEY_NPAGE:
            self.move_selection(self.page_size())
            return
        changed = False
        text = self.filter_query
        pos = self.filter_cursor
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            if pos > 0:
                text = text[: pos - 1] + text[pos:]
                pos -= 1
                changed = True
        elif ch == curses.KEY_DC:
            if pos < len(text):
                text = text[:pos] + text[pos + 1 :]
                changed = True
        elif ch == curses.KEY_LEFT:
            pos = max(0, pos - 1)
        elif ch == curses.KEY_RIGHT:
            pos = min(len(text), pos + 1)
        elif ch == curses.KEY_HOME:
            pos = 0
        elif ch == curses.KEY_END:
            pos = len(text)
        elif ch == 21:  # Ctrl-U
            text = text[pos:]
            pos = 0
            changed = True
        elif 32 <= ch < 127:
            text = text[:pos] + chr(ch) + text[pos:]
            pos += 1
            changed = True
        self.filter_query = text
        self.filter_cursor = pos
        if changed:
            self.rebuild_rows()

    # -- input ------------------------------------------------------------

    def handle_key(self, ch: int) -> None:
        if ch != curses.KEY_MOUSE:
            self.reset_hover()
        if self.mode == "confirm":
            self.handle_confirm_key(ch)
            return
        if self.mode == "rename":
            self.handle_rename_key(ch)
            return
        if self.mode == "move":
            self.handle_move_key(ch)
            return
        if self.mode == "filter":
            self.handle_filter_key(ch)
            return
        if ch in (ord("q"), 27, 3):
            self.action = "hide"
            return
        if self.error and ch == ord("r"):
            self.last_refresh = 0.0
            return
        if ch == ord("/"):
            self.open_filter()
            return
        if ch == ord("N"):
            self.create_session()
            return
        if not self.rows:
            return
        if ch in (curses.KEY_UP, ord("k")):
            self.move_selection(-1)
        elif ch in (curses.KEY_DOWN, ord("j")):
            self.move_selection(1)
        elif ch == curses.KEY_PPAGE:
            self.move_selection(-self.page_size())
        elif ch == curses.KEY_NPAGE:
            self.move_selection(self.page_size())
        elif ch in (curses.KEY_HOME, ord("g")):
            self.select_index(0)
        elif ch in (curses.KEY_END, ord("G")):
            self.select_index(len(self.rows) - 1)
        elif ch in (curses.KEY_ENTER, 10, 13):
            self.activate_selected()
        elif ch in (curses.KEY_RIGHT, ord("l")):
            self.expand_or_child()
        elif ch in (curses.KEY_LEFT, ord("h")):
            self.collapse_or_parent()
        elif ch == ord(" "):
            self.toggle_fold()
        elif ch == ord("p"):
            self.toggle_pin()
        elif ch == ord("r"):
            self.last_refresh = 0.0
        elif ch == ord("x"):
            self.open_confirm_kill()
        elif ch == ord("X"):
            target = self.target_for_row(self.selected_row())
            if target is not None:
                self.execute_kill(target)
        elif ch == ord("R"):
            self.open_rename()
        elif ch == ord("n"):
            self.create_window()
        elif ch == ord("m"):
            self.open_move()
        elif ch == ord("J"):
            self.reorder_pin(1)
        elif ch == ord("K"):
            self.reorder_pin(-1)
        elif ch == curses.KEY_MOUSE:
            self.handle_mouse()

    def reset_hover(self) -> None:
        self.hover_key = None
        self.hover_scroll = 0
        self.hover_started = 0.0
        self.hover_done = False

    def set_hover(self, key: str | None, restart_if_done: bool = False) -> None:
        if key != self.hover_key:
            self.hover_key = key
            self.hover_scroll = 0
            self.hover_started = time.monotonic() if key is not None else 0.0
            self.hover_done = False
        elif key is not None and restart_if_done and self.hover_done:
            self.hover_scroll = 0
            self.hover_started = time.monotonic()
            self.hover_done = False

    def hover_key_at_row(self, my: int) -> str | None:
        try:
            height, _ = self.stdscr.getmaxyx()
        except curses.error:
            return None
        footer = 1 if height >= 6 else 0
        list_top = 2
        list_bottom = height - footer
        rows_view_height = max(0, list_bottom - list_top)
        content_top = list_top
        if self.error and rows_view_height > 0:
            content_top += 1
            rows_view_height -= 1
        if rows_view_height <= 0:
            return None
        if not (content_top <= my < content_top + rows_view_height):
            return None
        index = self.scroll + (my - content_top)
        if not (0 <= index < len(self.rows)):
            return None
        row = self.rows[index]
        if row.kind == "spacer":
            return None
        return row.key

    def update_hover_scroll(self, width: int) -> None:
        if self.hover_key is None:
            return
        row = next((r for r in self.rows if r.key == self.hover_key), None)
        if row is None:
            self.reset_hover()
            return
        extent = model.row_scroll_extent(row, width, self.home)
        if extent <= 0 or self.hover_done:
            self.hover_scroll = 0
            return
        elapsed = time.monotonic() - self.hover_started
        if elapsed < HOVER_START_DELAY:
            self.hover_scroll = 0
            return
        step_time = elapsed - HOVER_START_DELAY
        scroll_time = extent * HOVER_SCROLL_INTERVAL
        if step_time < scroll_time:
            self.hover_scroll = int(step_time / HOVER_SCROLL_INTERVAL)
        elif step_time < scroll_time + HOVER_END_DELAY:
            self.hover_scroll = extent
        else:
            self.hover_scroll = 0
            self.hover_done = True

    def handle_mouse(self) -> bool:
        try:
            _, _mx, my, _, bstate = curses.getmouse()
        except curses.error:
            return False
        single = bool(bstate & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED))
        double = bool(bstate & curses.BUTTON1_DOUBLE_CLICKED)
        motion = bool(
            bstate & getattr(curses, "REPORT_MOUSE_POSITION", 0)
        ) and not (single or double)
        if motion:
            self.set_hover(self.hover_key_at_row(my), restart_if_done=True)
            return True
        if not (single or double):
            return False
        try:
            height, _ = self.stdscr.getmaxyx()
        except curses.error:
            return False
        footer = 1 if height >= 6 else 0
        list_top = 2
        list_bottom = height - footer
        if not (list_top <= my < list_bottom):
            return False
        index = self.scroll + (my - list_top)
        if not (0 <= index < len(self.rows)):
            return False
        if not model.is_selectable(self.rows[index]):
            return False
        row = self.rows[index]
        if double:
            self.select_index(index)
            if row.kind in ("window", "pinned", "pane", "agent") and row.window_id:
                self.toggle_pin()
            else:
                self.activate_selected()
            self.last_click_row = -1
            self.last_click_time = 0.0
            return False
        now = time.monotonic()
        if index == self.last_click_row and now - self.last_click_time < 0.25:
            return False
        self.last_click_row = index
        self.last_click_time = now
        self.select_index(index)
        self.activate_selected()
        return False

    # -- drawing ----------------------------------------------------------

    def draw(self) -> None:
        try:
            height, width = self.stdscr.getmaxyx()
        except curses.error:
            return
        if height <= 0 or width <= 0:
            return
        self.stdscr.erase()

        session_name = ""
        directory = ""
        if self.snapshot is not None:
            own = self.snapshot.panes.get(self.own_pane)
            if own is not None:
                own_window = self.snapshot.windows.get(own.window_id)
                if own_window is not None:
                    session_name = next(
                        (
                            s.name
                            for s in self.snapshot.sessions
                            if s.id == own_window.session_id
                        ),
                        "",
                    )
                    focused_pane = model.active_pane_for_window(own_window)
                    if focused_pane is not None:
                        directory = focused_pane.cwd
        self.draw_segments(
            0,
            model.compose_header(session_name, width, directory, self.home),
            width,
        )
        if height >= 2:
            self.draw_segments(1, model.compose_rule(width), width)

        footer_height = 1 if height >= 6 else 0
        list_top = 2
        list_bottom = height - footer_height
        view_height = max(0, list_bottom - list_top)
        content_top = list_top
        rows_view_height = view_height
        self.update_hover_scroll(width)

        if self.error and view_height > 0:
            self.draw_segments(
                list_top, model.compose_error(self.error, width), width
            )
            content_top += 1
            rows_view_height -= 1

        if rows_view_height > 0:
            if not self.rows:
                empty_text = "No matches" if self.mode == "filter" else "No panes"
                self.draw_segments(
                    content_top,
                    model.compose_message(empty_text, width),
                    width,
                )
            else:
                self.selected_index = max(
                    0, min(self.selected_index, len(self.rows) - 1)
                )
                self.scroll = model.ensure_scroll(
                    self.scroll, self.selected_index, rows_view_height, len(self.rows)
                )
                for offset in range(min(rows_view_height, len(self.rows))):
                    row_index = self.scroll + offset
                    if row_index >= len(self.rows):
                        break
                    row = self.rows[row_index]
                    if row.key == self.hover_key and self.hover_scroll > 0:
                        segments = model.compose_row_scrolled(
                            row, width, self.hover_scroll, home=self.home
                        )
                    else:
                        segments = model.compose_row(row, width, home=self.home)
                    self.draw_segments(
                        content_top + offset,
                        segments,
                        width,
                        selected=(
                            self.focused
                            and row_index == self.selected_index
                            and model.is_selectable(self.rows[row_index])
                        ),
                    )

        prompt_cursor: tuple[int, int] | None = None
        if footer_height:
            footer_y = height - 1
            if self.mode == "filter":
                segments, cursor_x = model.compose_input(
                    "/", self.filter_query, self.filter_cursor, width
                )
                prompt_cursor = (footer_y, cursor_x)
            elif self.mode == "rename":
                segments, cursor_x = model.compose_input(
                    "R> ", self.rename_text, self.rename_cursor, width
                )
                prompt_cursor = (footer_y, cursor_x)
            elif self.mode == "confirm":
                segments = model.compose_message("kill? y/N", width, "bold")
            elif self.mode == "move":
                segments = model.compose_message(
                    "move: ⏎ target esc", width, "bold"
                )
            else:
                segments = model.compose_footer(width)
            self.draw_segments(footer_y, segments, width)
        try:
            if prompt_cursor is not None:
                curses.curs_set(1)
                self.stdscr.move(prompt_cursor[0], prompt_cursor[1])
            else:
                curses.curs_set(0)
        except curses.error:
            pass
        try:
            self.stdscr.refresh()
        except curses.error:
            pass

    def draw_segments(
        self,
        y: int,
        segments: Sequence[tuple[str, str]],
        width: int,
        *,
        selected: bool = False,
    ) -> None:
        x = 0
        for text, style in segments:
            if not text:
                continue
            remaining = width - x
            if remaining <= 0:
                break
            piece = model.clip_text(text, remaining)
            if not piece:
                break
            attr = self.style_attr(style, selected)
            try:
                self.stdscr.addnstr(y, x, piece, len(piece), attr)
            except curses.error:
                pass
            x += model.display_width(piece)
        if selected and x < width:
            try:
                self.stdscr.addnstr(
                    y, x, " " * (width - x), width - x, curses.A_REVERSE
                )
            except curses.error:
                pass

    # -- main loop --------------------------------------------------------

    def run(self) -> None:
        if not self.own_pane:
            self.action = "quit"
            return
        self.branch_poller.start()
        try:
            self._run_loop()
        finally:
            write_terminal(MOUSE_MOTION_OFF)
            self.branch_poller.close()

    def _run_loop(self) -> None:
        while self.action is None:
            now = time.monotonic()
            if self.snapshot is None or now - self.last_refresh >= self.cfg.refresh:
                try:
                    self.load()
                    self.error = ""
                except TmuxError as exc:
                    self.error = str(exc)
                self.last_refresh = now
                if self.action is not None:
                    break
            if self.window_active:
                self.refresh_focus()
            self.draw()
            remaining = self.cfg.refresh - (time.monotonic() - self.last_refresh)
            if self.hover_key is not None and not self.hover_done:
                focus_cap = 80
            elif self.focused or self.window_active:
                focus_cap = 200
            else:
                focus_cap = 500
            timeout_ms = int(max(50, min(remaining * 1000, focus_cap)))
            self.stdscr.timeout(timeout_ms)
            try:
                ch = self.stdscr.getch()
            except KeyboardInterrupt:
                self.action = "hide"
                break
            except curses.error:
                continue
            if ch != -1:
                if ch == curses.KEY_MOUSE:
                    if not self.handle_mouse():
                        self.focused = True
                        self.window_active = True
                elif ch != curses.KEY_RESIZE:
                    self.focused = True
                    self.window_active = True
                    self.handle_key(ch)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sidebar.py")
    parser.add_argument(
        "command",
        nargs="?",
        default="ui",
        choices=(
            "ui",
            "toggle",
            "ensure",
            "ensure-all",
            "close-all",
            "resurrect-hook",
        ),
    )
    parser.add_argument("target", nargs="*")
    args = parser.parse_args(argv)
    cfg = Config.load()
    if args.command == "toggle":
        return cmd_toggle(cfg)
    if args.command == "ensure":
        return cmd_ensure(cfg, args.target[0] if args.target else "")
    if args.command == "ensure-all":
        return cmd_ensure_all(cfg)
    if args.command == "close-all":
        return cmd_close_all(cfg)
    if args.command == "resurrect-hook":
        kind = args.target[0] if args.target else ""
        return cmd_resurrect_hook(cfg, kind, args.target[1:])
    return cmd_ui(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
