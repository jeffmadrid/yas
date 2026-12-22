"""Pure data model and rendering helpers for the yas tmux sidebar.

This module contains no tmux I/O and no curses code so its parsing,
tree-building, agent detection, and line composition can be tested in
isolation.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterable, Mapping, Sequence
import os
import unicodedata

SEP = "\t"

PANE_FIELDS = (
    "session_id",
    "session_name",
    "session_attached",
    "window_id",
    "window_index",
    "window_name",
    "window_active",
    "window_flags",
    "window_zoomed_flag",
    "pane_id",
    "pane_index",
    "pane_active",
    "pane_current_command",
    "pane_current_path",
    "pane_pid",
    "pane_dead",
    "@yas_sidebar",
    "@yas_return_pane",
    "@yas_agent",
    "@yas_status",
    "@yas_pane_name",
    "@yas_session",
    "pane_title",
)

# ---------------------------------------------------------------------------
# Cell-width helpers
# ---------------------------------------------------------------------------


def char_width(ch: str) -> int:
    """Terminal cell width for a single character."""
    if not ch:
        return 0
    if ch in ("\n", "\r", "\t", "\x00"):
        return 0
    if unicodedata.combining(ch):
        return 0
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def display_width(text: str) -> int:
    return sum(char_width(ch) for ch in text)


def clip_text(text: str, max_width: int) -> str:
    """Keep the longest prefix of text that fits in max_width cells."""
    if max_width <= 0:
        return ""
    out: list[str] = []
    used = 0
    for ch in text:
        w = char_width(ch)
        if used + w > max_width:
            break
        out.append(ch)
        used += w
    return "".join(out)


def truncate(text: str, max_width: int, ellipsis: str = "…") -> str:
    if display_width(text) <= max_width:
        return text
    return clip_text(text, max_width - 1) + ellipsis if max_width > 0 else ""


Segment = tuple[str, str]


def segs_width(segments: Sequence[Segment]) -> int:
    return sum(display_width(text) for text, _ in segments)


def truncate_segments(
    segments: Sequence[Segment], max_width: int, ellipsis: str = "…"
) -> list[Segment]:
    """Clip styled segments to at most max_width cells, adding an ellipsis."""
    if max_width <= 0:
        return []
    segs = [(text, style) for text, style in segments if text]
    if segs_width(segs) <= max_width:
        return segs
    ell_width = display_width(ellipsis)
    budget = max(0, max_width - ell_width)
    out: list[Segment] = []
    used = 0
    ell_style = "muted"
    truncated = False
    for text, style in segs:
        part: list[str] = []
        for ch in text:
            w = char_width(ch)
            if used + w > budget:
                truncated = True
                ell_style = style
                break
            part.append(ch)
            used += w
        if part:
            out.append(("".join(part), style))
        if truncated:
            break
    if ell_width and ell_width <= max_width:
        out.append((ellipsis, ell_style))
    return out


def _safe(text: str) -> str:
    return "".join(
        ch if ch >= " " and ch != "\x7f" and ch != SEP else " " for ch in text
    )


# ---------------------------------------------------------------------------
# Tmux listing parsing
# ---------------------------------------------------------------------------


def _int(value: str, default: int = 0) -> int:
    try:
        return int(value.strip())
    except (ValueError, AttributeError):
        return default


def _flag(value: str) -> bool:
    return value.strip().lower() in ("1", "on", "true", "yes")


@dataclass
class Pane:
    id: str
    index: int
    active: bool
    command: str
    cwd: str
    pid: int
    dead: bool
    agent_opt: str
    status_opt: str
    sidebar: bool
    return_pane: str
    # Window/session context repeated on each pane.
    session_id: str
    session_name: str
    session_attached: bool
    window_id: str
    window_index: int
    window_name: str
    window_active: bool
    window_flags: str
    window_zoomed: bool
    detected_agent: str = ""
    pane_name: str = ""
    session_opt: str = ""
    pane_title: str = ""
    opened_age: int | None = None


def parse_panes_output(output: str) -> list[Pane]:
    """Parse `tmux list-panes -a -F <PANE_FIELDS>` output."""
    panes: list[Pane] = []
    expected = len(PANE_FIELDS)
    for line in output.splitlines():
        if not line:
            continue
        parts = line.split(SEP, expected - 1)
        if len(parts) < expected:
            continue
        values = dict(zip(PANE_FIELDS, parts))
        panes.append(
            Pane(
                id=values["pane_id"],
                index=_int(values["pane_index"]),
                active=_flag(values["pane_active"]),
                command=_safe(values["pane_current_command"]).strip(),
                cwd=values["pane_current_path"],
                pid=_int(values["pane_pid"]),
                dead=_flag(values["pane_dead"]),
                agent_opt=values["@yas_agent"].strip(),
                status_opt=values["@yas_status"].strip(),
                sidebar=_flag(values["@yas_sidebar"]),
                return_pane=values["@yas_return_pane"].strip(),
                session_id=values["session_id"],
                session_name=_safe(values["session_name"]),
                session_attached=_int(values["session_attached"]) > 0,
                window_id=values["window_id"],
                window_index=_int(values["window_index"]),
                window_name=_safe(values["window_name"]),
                window_active=_flag(values["window_active"]),
                window_flags=values["window_flags"].strip(),
                window_zoomed=_flag(values["window_zoomed_flag"]),
                pane_name=_safe(values.get("@yas_pane_name", "")).strip(),
                session_opt=_safe(values.get("@yas_session", "")).strip(),
                pane_title=_safe(values.get("pane_title", "")).strip(),
            )
        )
    return panes


# ---------------------------------------------------------------------------
# Agent detection
# ---------------------------------------------------------------------------

DEFAULT_AGENTS = (
    "claude",
    "codex",
    "aider",
    "gemini",
    "opencode",
    "omp",
    "cursor-agent",
    "cursor",
    "amp",
    "goose",
    "crush",
    "droid",
    "qwen",
    "copilot",
    "cline",
    "hermes",
    "openclaw",
    "codebuff",
    "continue",
    "roo",
)

_INTERPRETERS = {"node", "nodejs", "bun", "deno", "ruby", "perl"}
_SHELLS = {"sh", "bash", "zsh", "fish", "dash", "ksh"}
_WRAPPERS = {"env", "sudo", "nohup", "nice", "command", "exec", "time"}


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    args: str
    age: int | None = None


def parse_etime(value: str) -> int | None:
    """Parse a `ps etime` duration (`[[DD-]hh:]mm:ss`) into seconds."""
    value = value.strip()
    if not value:
        return None
    days = 0
    if "-" in value:
        day_part, value = value.split("-", 1)
        try:
            days = int(day_part)
        except ValueError:
            return None
    parts = value.split(":")
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    if len(numbers) == 2:
        hours = 0
        minutes, seconds = numbers
    elif len(numbers) == 3:
        hours, minutes, seconds = numbers
    else:
        return None
    if days < 0 or hours < 0 or minutes < 0 or seconds < 0:
        return None
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def parse_process_table(output: str) -> dict[int, Proc]:
    """Parse `ps -axo pid=,ppid=,etime=,args=` output."""
    procs: dict[int, Proc] = {}
    for line in output.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        age = parse_etime(parts[2])
        args = parts[3] if len(parts) > 3 else ""
        pid = _int(parts[0])
        ppid = _int(parts[1])
        if pid > 0:
            procs[pid] = Proc(pid=pid, ppid=ppid, args=args, age=age)
    return procs


def _basename(token: str) -> str:
    return Path(token).name.lower()


def agent_candidates(args: str) -> list[str]:
    """Likely executable names for a process command line.

    Only the executable itself, or the script/module launched by an
    interpreter, is considered. Arguments to unrelated commands (for
    example `rg claude`) are deliberately ignored.
    """
    tokens = args.split()
    while tokens:
        base = _basename(tokens[0])
        if base in _WRAPPERS:
            tokens = tokens[1:]
            while tokens and (tokens[0].startswith("-") or "=" in tokens[0]):
                tokens = tokens[1:]
            continue
        break
    if not tokens:
        return []
    exe = _basename(tokens[0])
    out = [exe] if exe else []
    if exe in _INTERPRETERS or exe in _SHELLS or exe.startswith("python"):
        found = 0
        for token in tokens[1:]:
            if token.startswith("-"):
                continue
            name = _basename(token)
            if name:
                out.append(name)
                found += 1
                if found >= 3:
                    break
    return out


def _match_agent(args: str, known: set[str]) -> str:
    for candidate in agent_candidates(args):
        if candidate in known:
            return candidate
    return ""


def detect_agents(
    panes: Sequence[Pane],
    procs: dict[int, Proc] | None = None,
    extra_agents: Iterable[str] = (),
) -> None:
    """Fill Pane.detected_agent using pane command plus process descendants."""
    known = {name.lower() for name in DEFAULT_AGENTS}
    for name in extra_agents:
        name = name.strip().lower()
        if name:
            known.add(name)
    procs = procs or {}
    children: dict[int, list[Proc]] = defaultdict(list)
    for proc in procs.values():
        children[proc.ppid].append(proc)
    for pane in panes:
        if pane.sidebar:
            continue
        detected = ""
        if pane.pid:
            queue = deque([pane.pid])
            seen: set[int] = set()
            while queue and not detected:
                pid = queue.popleft()
                if pid in seen:
                    continue
                seen.add(pid)
                proc = procs.get(pid)
                if proc is None:
                    continue
                detected = _match_agent(proc.args, known)
                if not detected:
                    for child in children.get(pid, ()):
                        if child.pid not in seen:
                            queue.append(child.pid)
        if not detected and pane.command:
            if _basename(pane.command) in known:
                detected = _basename(pane.command)
        pane.detected_agent = detected


def assign_pane_ages(
    panes: Sequence[Pane],
    procs: dict[int, Proc] | None = None,
) -> None:
    """Fill Pane.opened_age from each pane's root process elapsed time."""
    procs = procs or {}
    for pane in panes:
        proc = procs.get(pane.pid) if pane.pid else None
        pane.opened_age = proc.age if proc is not None else None


# ---------------------------------------------------------------------------
# Statuses and badges
# ---------------------------------------------------------------------------

STATUS_GLYPHS = {
    "working": "●",
    "waiting": "◐",
    "done": "✓",
    "error": "✗",
    "running": "◆",
    "idle": "○",
}

STATUS_ALIASES = {
    "active": "working",
    "busy": "working",
    "in_progress": "working",
    "in-progress": "working",
    "needs-input": "waiting",
    "needs_input": "waiting",
    "input": "waiting",
    "blocked": "waiting",
    "asking": "waiting",
    "paused": "waiting",
    "complete": "done",
    "completed": "done",
    "finished": "done",
    "success": "done",
    "failed": "error",
    "failure": "error",
    "inactive": "idle",
    "live": "running",
    "on": "running",
}


@dataclass(frozen=True)
class Badge:
    glyph: str
    label: str
    status: str


def normalize_status(value: str) -> str:
    value = (value or "").strip().lower()
    if not value:
        return ""
    value = STATUS_ALIASES.get(value, value)
    return value if value in STATUS_GLYPHS else "running"


def pane_badge(pane: Pane) -> Badge | None:
    agent = pane.agent_opt.strip() or pane.detected_agent
    raw_status = pane.status_opt.strip()
    if raw_status:
        status = normalize_status(raw_status)
    elif agent:
        status = "running"
    else:
        return None
    label = agent if agent else status
    return Badge(glyph=STATUS_GLYPHS[status], label=label, status=status)


def session_name_from_pane_title(title: str) -> str:
    """Strip common agent prefixes such as `OC | ` or `π > ` from a title."""
    title = _safe(title).strip()
    if not title:
        return ""
    for separator in (" | ", " > ", " › ", " » "):
        if separator not in title:
            continue
        head, tail = title.rsplit(separator, 1)
        tail = tail.strip()
        if tail and display_width(head.strip()) <= 4:
            return tail
        break
    return title


def pane_session_name(pane: Pane) -> str:
    """Explicit @yas_session, or an agent's terminal title as a fallback."""
    if pane.session_opt:
        return pane.session_opt
    badge = pane_badge(pane)
    if badge is None:
        return ""
    title = session_name_from_pane_title(pane.pane_title)
    if not title or title in (pane.command, badge.label):
        return ""
    return title


def visible_panes(window: "Window") -> list[Pane]:
    return [pane for pane in window.panes if not pane.sidebar]


def sidebar_panes(window: "Window") -> list[Pane]:
    return [pane for pane in window.panes if pane.sidebar]


def active_pane_for_window(window: "Window") -> Pane | None:
    """The non-sidebar pane that should be considered/selected as active."""
    panes = visible_panes(window)
    if not panes:
        return None
    for pane in panes:
        if pane.active:
            return pane
    for side in window.panes:
        if side.sidebar and side.return_pane:
            for pane in panes:
                if pane.id == side.return_pane:
                    return pane
    return panes[0]


# ---------------------------------------------------------------------------
# Snapshot and tree
# ---------------------------------------------------------------------------


@dataclass
class Window:
    id: str
    session_id: str
    index: int
    name: str
    active: bool
    flags: str
    zoomed: bool
    panes: list[Pane] = field(default_factory=list)


@dataclass
class Session:
    id: str
    name: str
    attached: bool
    windows: list[Window] = field(default_factory=list)


@dataclass
class Snapshot:
    sessions: list[Session]
    windows: dict[str, Window]
    panes: dict[str, Pane]


def build_snapshot(panes: Sequence[Pane]) -> Snapshot:
    by_window: dict[str, list[Pane]] = defaultdict(list)
    for pane in panes:
        by_window[pane.window_id].append(pane)

    all_windows: dict[str, Window] = {}
    session_meta: dict[str, tuple[str, bool]] = {}
    for window_id, window_panes in by_window.items():
        window_panes.sort(key=lambda p: (p.index, p.id))
        first = window_panes[0]
        all_windows[window_id] = Window(
            id=window_id,
            session_id=first.session_id,
            index=first.window_index,
            name=first.window_name,
            active=first.window_active,
            flags=first.window_flags,
            zoomed=first.window_zoomed,
            panes=list(window_panes),
        )
        session_meta.setdefault(
            first.session_id, (first.session_name, first.session_attached)
        )

    by_session: dict[str, list[Window]] = defaultdict(list)
    for window in all_windows.values():
        by_session[window.session_id].append(window)

    sessions: list[Session] = []
    for session_id, (name, attached) in session_meta.items():
        windows = sorted(
            by_session.get(session_id, []), key=lambda w: (w.index, w.id)
        )
        visible_windows = [w for w in windows if visible_panes(w)]
        if not visible_windows:
            continue
        sessions.append(
            Session(id=session_id, name=name, attached=attached, windows=visible_windows)
        )
    sessions.sort(key=lambda s: (s.name.casefold(), s.name, s.id))
    return Snapshot(
        sessions=sessions,
        windows=all_windows,
        panes={pane.id: pane for pane in panes},
    )


def session_directory(session: Session) -> str:
    """Directory of the session's active window's active non-sidebar pane."""
    if not session.windows:
        return ""
    window = next((w for w in session.windows if w.active), session.windows[0])
    pane = active_pane_for_window(window)
    return pane.cwd if pane is not None else ""


def initial_expansion(snapshot: Snapshot) -> tuple[set[str], set[str]]:
    """Initial expanded keys: every session and every visible window."""
    expanded_sessions = {session.id for session in snapshot.sessions}
    expanded_windows = {
        window.id for session in snapshot.sessions for window in session.windows
    }
    return expanded_sessions, expanded_windows


@dataclass
class Row:
    kind: str  # "session" | "branch" | "window" | "pane" | ...
    key: str
    session_id: str
    window_id: str | None
    pane_id: str | None
    depth: int
    index: str
    title: str
    expandable: bool = False
    expanded: bool = False
    active: bool = False
    badge: Badge | None = None
    badge_count: int = 0
    window_count: int = 0
    attached: bool = False
    zoomed: bool = False
    bell: bool = False
    dead: bool = False
    context: str = ""
    context_only: bool = False
    branch: str = ""
    agent_session: str = ""


def is_selectable(row: Row) -> bool:
    return (
        row.kind
        not in ("heading", "spacer", "placeholder", "branch", "session_name")
        and not row.context_only
    )


def pane_display_title(pane: Pane) -> str:
    return pane.pane_name or pane.command or "?"


def fuzzy_match(query: str, text: str) -> bool:
    """Case-insensitive subsequence match for each whitespace-separated token."""
    tokens = query.casefold().split()
    if not tokens:
        return True
    haystack = text.casefold()
    for token in tokens:
        pos = 0
        for ch in token:
            pos = haystack.find(ch, pos)
            if pos < 0:
                return False
            pos += 1
    return True


def row_search_text(row: Row) -> str:
    if not is_selectable(row):
        return ""
    parts = [row.title]
    if row.kind in ("window", "pinned"):
        parts.append(row.index)
    if row.kind == "pinned":
        parts.append(row.context)
    if row.kind in ("window", "pinned", "pane", "agent") and row.agent_session:
        parts.append(row.agent_session)
    if row.kind == "session" and row.branch:
        parts.append(row.branch)
    if row.kind == "pane" and row.badge is not None:
        parts.append(row.badge.label)
    if row.kind == "agent":
        if row.badge is not None:
            parts.append(row.badge.label)
        parts.append(row.context)
    return " ".join(part for part in parts if part)


def filter_rows(rows: Sequence[Row], query: str) -> list[Row]:
    """Keep fuzzy matches plus dimmed (unselectable) ancestor context."""
    if not query.strip():
        return list(rows)
    direct = {
        index
        for index, row in enumerate(rows)
        if is_selectable(row) and fuzzy_match(query, row_search_text(row))
    }
    if not direct:
        return []
    kept = set(direct)
    for index in direct:
        parent = parent_row_index(rows, index)
        while parent is not None and parent not in kept:
            kept.add(parent)
            parent = parent_row_index(rows, parent)
    key_index = {row.key: index for index, row in enumerate(rows)}
    out: list[Row] = []
    for index, row in enumerate(rows):
        if index in direct:
            out.append(row)
        elif index in kept:
            out.append(replace(row, context_only=True, expandable=True, expanded=True))
        elif row.kind == "branch":
            parent_index = key_index.get(f"s:{row.session_id}")
            if parent_index is not None and parent_index in kept:
                out.append(replace(row, context_only=True))
        elif row.kind == "session_name":
            if row.key.startswith("sna:") and row.pane_id:
                parent_key = f"a:{row.pane_id}"
            elif row.pane_id:
                parent_key = f"p:{row.pane_id}"
            else:
                parent_key = f"pin:{row.window_id}"
            parent_index = key_index.get(parent_key)
            if parent_index is not None and parent_index in kept:
                out.append(replace(row, context_only=True))
    return out


def bump_pane_order(order: Sequence[str], pane_id: str) -> list[str]:
    """Move pane_id to the front of the recency order."""
    if not pane_id:
        return list(order)
    return [pane_id] + [pid for pid in order if pid != pane_id]


def reorder_pinned_ids(
    pinned_ids: Sequence[str],
    visible_ids: Iterable[str],
    window_id: str,
    delta: int,
) -> list[str]:
    """Move a visible pinned window by delta, preserving hidden entries."""
    ordered = list(pinned_ids)
    visible = set(visible_ids)
    shown = [wid for wid in ordered if wid in visible]
    try:
        position = shown.index(window_id)
    except ValueError:
        return ordered
    target = position + delta
    if target < 0 or target >= len(shown) or delta == 0:
        return ordered
    other = shown[target]
    first = ordered.index(window_id)
    second = ordered.index(other)
    ordered[first], ordered[second] = ordered[second], ordered[first]
    return ordered


def input_viewport(text: str, cursor: int, width: int) -> tuple[str, int]:
    """Return visible prompt text and the cursor column within width cells."""
    cursor = max(0, min(cursor, len(text)))
    if width <= 0:
        return "", 0
    start = 0
    while start < cursor and display_width(text[start:cursor]) >= width:
        start += 1
    visible = text[start:]
    cursor_col = display_width(text[start:cursor])
    if cursor == len(text) and cursor_col >= width:
        while start < cursor and display_width(text[start:]) >= width:
            start += 1
        visible = text[start:]
        cursor_col = display_width(text[start:cursor])
    return visible, cursor_col


def compact_path(cwd: str, home: str | None = None, max_width: int = 18) -> str:
    if not cwd:
        return ""
    path = cwd
    home = home if home is not None else os.path.expanduser("~")
    if home and (path == home or path.startswith(home + "/")):
        path = "~" + path[len(home):]
    if display_width(path) <= max_width:
        return path
    parts = [part for part in path.split("/") if part]
    if not parts:
        return truncate(path, max_width)
    included = [parts[-1]]
    used = display_width(parts[-1])
    for part in reversed(parts[:-1]):
        plus = display_width(part) + 1
        if used + plus + 2 <= max_width:
            included.insert(0, part)
            used += plus
        else:
            break
    if len(included) == len(parts):
        return truncate(path, max_width)
    return truncate("…/" + "/".join(included), max_width)


def build_rows(
    snapshot: Snapshot,
    expanded_sessions: set[str],
    expanded_windows: set[str],
    own_session_id: str | None = None,
    own_window_id: str | None = None,
    home: str | None = None,
    pinned_ids: Sequence[str] = (),
    session_branches: Mapping[str, str] | None = None,
    pane_order: Sequence[str] = (),
) -> list[Row]:
    focused_pane_id: str | None = None
    if own_window_id:
        own_window = snapshot.windows.get(own_window_id)
        if own_window is not None:
            focused_pane = active_pane_for_window(own_window)
            if focused_pane is not None:
                focused_pane_id = focused_pane.id
    rows: list[Row] = []
    session_names = {session.id: session.name for session in snapshot.sessions}
    pinned_rows: list[Row] = []
    seen_pinned: set[str] = set()
    for window_id in pinned_ids:
        if window_id in seen_pinned:
            continue
        seen_pinned.add(window_id)
        window = snapshot.windows.get(window_id)
        if window is None or not visible_panes(window):
            continue
        active_pane = active_pane_for_window(window)
        pinned_session = (
            pane_session_name(active_pane) if active_pane is not None else ""
        )
        pinned_rows.append(
            Row(
                kind="pinned",
                key=f"pin:{window.id}",
                session_id=window.session_id,
                window_id=window.id,
                pane_id=None,
                depth=0,
                index=str(window.index),
                title=window.name or "?",
                active=window.id == own_window_id,
                zoomed=window.zoomed,
                bell="!" in window.flags,
                context=session_names.get(window.session_id, ""),
                agent_session=pinned_session,
            )
        )
        if pinned_session:
            pinned_rows.append(
                Row(
                    kind="session_name",
                    key=f"snw:{window.id}",
                    session_id=window.session_id,
                    window_id=window.id,
                    pane_id=None,
                    depth=2,
                    index="",
                    title=pinned_session,
                )
            )
    rows.append(
        Row(
            kind="heading",
            key="heading:pinned",
            session_id="",
            window_id=None,
            pane_id=None,
            depth=0,
            index="",
            title="pinned",
        )
    )
    if pinned_rows:
        rows.extend(pinned_rows)
    else:
        rows.append(
            Row(
                kind="placeholder",
                key="placeholder:pinned",
                session_id="",
                window_id=None,
                pane_id=None,
                depth=0,
                index="",
                title="None",
            )
        )
    rows.append(
        Row(
            kind="spacer",
            key="spacer:pinned",
            session_id="",
            window_id=None,
            pane_id=None,
            depth=0,
            index="",
            title="",
        )
    )
    rows.append(
        Row(
            kind="heading",
            key="heading:sessions",
            session_id="",
            window_id=None,
            pane_id=None,
            depth=0,
            index="",
            title="sessions",
        )
    )
    for session in snapshot.sessions:
        session_expanded = session.id in expanded_sessions
        rows.append(
            Row(
                kind="session",
                key=f"s:{session.id}",
                session_id=session.id,
                window_id=None,
                pane_id=None,
                depth=0,
                index="",
                title=session.name,
                expandable=bool(session.windows),
                expanded=session_expanded,
                active=session.id == own_session_id,
                window_count=len(session.windows),
                attached=session.attached,
                branch=(session_branches or {}).get(session.id, ""),
            )
        )
        session_branch = (session_branches or {}).get(session.id, "").strip()
        if session_branch:
            rows.append(
                Row(
                    kind="branch",
                    key=f"b:{session.id}",
                    session_id=session.id,
                    window_id=None,
                    pane_id=None,
                    depth=1,
                    index="",
                    title=session_branch,
                    branch=session_branch,
                )
            )
        if not session_expanded:
            continue
        for window in session.windows:
            window_expanded = window.id in expanded_windows
            visible = visible_panes(window)
            rows.append(
                Row(
                    kind="window",
                    key=f"w:{window.id}",
                    session_id=session.id,
                    window_id=window.id,
                    pane_id=None,
                    depth=1,
                    index=str(window.index),
                    title=window.name or "?",
                    expandable=bool(visible),
                    expanded=window_expanded,
                    active=window.id == own_window_id,
                    zoomed=window.zoomed,
                    bell="!" in window.flags,
                )
            )
            if not window_expanded:
                continue
            for pane in visible:
                pane_title = pane_display_title(pane)
                if pane.dead:
                    pane_title = f"{pane_title} (dead)"
                pane_session = pane_session_name(pane)
                rows.append(
                    Row(
                        kind="pane",
                        key=f"p:{pane.id}",
                        session_id=session.id,
                        window_id=window.id,
                        pane_id=pane.id,
                        depth=2,
                        index=str(pane.index),
                        title=pane_title,
                        active=(
                            focused_pane_id is not None
                            and pane.id == focused_pane_id
                        ),
                        badge=pane_badge(pane),
                        dead=pane.dead,
                        agent_session=pane_session,
                    )
                )
                if pane_session:
                    rows.append(
                        Row(
                            kind="session_name",
                            key=f"sn:{pane.id}",
                            session_id=session.id,
                            window_id=window.id,
                            pane_id=pane.id,
                            depth=3,
                            index="",
                            title=pane_session,
                        )
                    )

    rows.append(
        Row(
            kind="spacer",
            key="spacer:agents",
            session_id="",
            window_id=None,
            pane_id=None,
            depth=0,
            index="",
            title="",
        )
    )
    rows.append(
        Row(
            kind="heading",
            key="heading:agents",
            session_id="",
            window_id=None,
            pane_id=None,
            depth=0,
            index="",
            title="agents",
        )
    )
    agent_entries: list[tuple[Pane, Badge]] = []
    for pane in snapshot.panes.values():
        if pane.sidebar:
            continue
        badge = pane_badge(pane)
        if badge is not None:
            agent_entries.append((pane, badge))

    order_index = {pane_id: index for index, pane_id in enumerate(pane_order)}

    def agent_sort_key(entry: tuple[Pane, Badge]) -> tuple[int, int, int, str]:
        pane = entry[0]
        pane_number = _int(pane.id.lstrip("%"))
        rank = order_index.get(pane.id)
        if rank is not None:
            return (0, rank, -pane_number, pane.id)
        if pane.opened_age is None:
            return (2, 0, -pane_number, pane.id)
        return (1, pane.opened_age, -pane_number, pane.id)

    agent_entries.sort(key=agent_sort_key)
    if agent_entries:
        for pane, badge in agent_entries:
            agent_session = pane_session_name(pane)
            rows.append(
                Row(
                    kind="agent",
                    key=f"a:{pane.id}",
                    session_id=pane.session_id,
                    window_id=pane.window_id,
                    pane_id=pane.id,
                    depth=0,
                    index=str(pane.window_index),
                    title="",
                    active=focused_pane_id is not None and pane.id == focused_pane_id,
                    badge=badge,
                    context=pane.session_name,
                    agent_session=agent_session,
                )
            )
            if agent_session:
                rows.append(
                    Row(
                        kind="session_name",
                        key=f"sna:{pane.id}",
                        session_id=pane.session_id,
                        window_id=pane.window_id,
                        pane_id=pane.id,
                        depth=1,
                        index="",
                        title=agent_session,
                    )
                )
    else:
        rows.append(
            Row(
                kind="placeholder",
                key="placeholder:agents",
                session_id="",
                window_id=None,
                pane_id=None,
                depth=0,
                index="",
                title="None",
            )
        )
    return rows


def parent_row_index(rows: Sequence[Row], index: int) -> int | None:
    if index < 0 or index >= len(rows):
        return None
    row = rows[index]
    if row.kind == "window":
        target = f"s:{row.session_id}"
    elif row.kind == "pane":
        target = f"w:{row.window_id}"
    else:
        return None
    for i in range(index - 1, -1, -1):
        if rows[i].key == target:
            return i
    return None


def child_row_index(rows: Sequence[Row], index: int) -> int | None:
    if 0 <= index < len(rows) - 1 and rows[index + 1].depth > rows[index].depth:
        return index + 1
    return None


def ensure_scroll(offset: int, selected: int, view_height: int, row_count: int) -> int:
    if view_height <= 0 or row_count <= 0:
        return 0
    selected = max(0, min(selected, row_count - 1))
    offset = max(0, min(offset, max(0, row_count - view_height)))
    if selected < offset:
        offset = selected
    elif selected >= offset + view_height:
        offset = selected - view_height + 1
    return max(0, offset)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def layout_segments(
    left: Sequence[Segment], right: Sequence[Segment], width: int
) -> list[Segment]:
    """Lay out left and right-aligned styled text into exactly `width` cells."""
    if width <= 0:
        return []
    left_segs = [(text, style) for text, style in left if text]
    right_segs = [(text, style) for text, style in right if text]
    right_width = segs_width(right_segs)
    if right_segs and width - right_width >= 4:
        left_budget = width - right_width - 1
        left_segs = truncate_segments(left_segs, left_budget)
        left_width = segs_width(left_segs)
        pad = width - left_width - right_width
        if pad >= 0:
            out = list(left_segs)
            if pad:
                out.append((" " * pad, "normal"))
            out.extend(right_segs)
            return out
    left_segs = truncate_segments(left_segs, width)
    left_width = segs_width(left_segs)
    if left_width < width:
        left_segs = list(left_segs) + [(" " * (width - left_width), "normal")]
    return left_segs


def badge_segments(badge: Badge, count: int = 0) -> list[Segment]:
    segments: list[Segment] = [
        (badge.glyph, badge.status),
        (" ", badge.status),
        (_safe(badge.label), badge.status),
    ]
    if count > 1:
        segments.append((f" +{count - 1}", "muted"))
    return segments


def _window_indicators(row: Row) -> list[Segment]:
    groups: list[list[Segment]] = []
    if row.bell:
        groups.append([("!", "waiting")])
    if row.zoomed:
        groups.append([("Z", "muted")])
    right: list[Segment] = []
    for i, group in enumerate(groups):
        if i:
            right.append((" ", "normal"))
        right.extend(group)
    return right


def _row_parts(row: Row) -> tuple[list[Segment], list[Segment]]:
    title = _safe(row.title)
    if row.kind == "spacer":
        return [], []
    if row.kind in ("heading", "placeholder"):
        return [(title, "muted")], []
    if row.kind == "branch":
        if not title:
            return [], []
        return [("⎇ ", "muted"), (title, "muted")], []
    if row.kind == "session_name":
        if not title:
            return [], []
        return [("  " * row.depth, "normal"), (title, "muted")], []
    right: list[Segment] = []
    if row.kind == "session":
        glyph = "▾" if row.expanded else ("▸" if row.expandable else " ")
        session_style = (
            "muted" if row.context_only else ("accent" if row.active else "bold")
        )
        left: list[Segment] = [
            (glyph, "muted"),
            (" ", "normal"),
            (title, session_style),
        ]
        right = [(f"{row.window_count}w", "muted")]
    elif row.kind == "pinned":
        left = [
            ("★ ", "muted" if row.context_only else "accent"),
            (_safe(row.index) + " ", "muted"),
            (
                title,
                "muted"
                if row.context_only
                else ("accent" if row.active else "normal"),
            ),
        ]
        right = _window_indicators(row)
        if row.context:
            context = [(_safe(row.context), "muted")]
            if right:
                right = right + [("  ", "normal")] + context
            else:
                right = context
    elif row.kind == "window":
        left = [
            ("  " * row.depth, "normal"),
            ("▾" if row.expanded else ("▸" if row.expandable else " "), "muted"),
            (" ", "normal"),
            (_safe(row.index) + " ", "muted"),
            (
                title,
                "muted"
                if row.context_only
                else ("accent" if row.active else "normal"),
            ),
        ]
        right = _window_indicators(row)
    elif row.kind == "agent":
        if row.badge is not None:
            left = [
                (row.badge.glyph, row.badge.status),
                (" ", "normal"),
                (
                    _safe(row.badge.label),
                    "accent" if row.active else "bold",
                ),
            ]
        else:
            left = []
        if row.context:
            right = [(_safe(row.context), "muted")]
    else:  # pane
        title_style = (
            "muted"
            if row.dead or row.context_only
            else ("accent" if row.active else "normal")
        )
        left = [
            ("  " * row.depth, "normal"),
            ("●" if row.active else " ", "accent" if row.active else "normal"),
            (" ", "normal"),
            (title, title_style),
        ]
        if row.badge is not None:
            right = badge_segments(row.badge, row.badge_count)
    return left, right


def compose_row(row: Row, width: int, home: str | None = None) -> list[Segment]:
    if width <= 0:
        return []
    left, right = _row_parts(row)
    if row.kind == "branch":
        segs = [(text, style) for text, style in left if text]
        if segs_width(segs) > width:
            segs = truncate_segments(segs, width)
        total = segs_width(segs)
        out: list[Segment] = []
        if total < width:
            out.append((" " * (width - total), "normal"))
        out.extend(segs)
        return out
    return layout_segments(left, right, width)


def shift_segments(
    segments: Sequence[Segment], offset: int, max_width: int
) -> list[Segment]:
    """Drop `offset` cells from the left and clip to max_width."""
    if max_width <= 0:
        return []
    out: list[Segment] = []
    used = 0
    remaining_offset = max(0, offset)
    for text, style in segments:
        if not text:
            continue
        if remaining_offset > 0:
            consumed = 0
            index = 0
            while index < len(text) and consumed < remaining_offset:
                consumed += char_width(text[index])
                index += 1
            remaining_offset = max(0, remaining_offset - consumed)
            text = text[index:]
        if not text:
            continue
        room = max_width - used
        if room <= 0:
            break
        piece = clip_text(text, room)
        if piece:
            out.append((piece, style))
            used += display_width(piece)
        if display_width(text) > room:
            break
    return out


def row_scroll_extent(
    row: Row, width: int, home: str | None = None
) -> int:
    """Maximum useful horizontal scroll offset for a row."""
    if width <= 0:
        return 0
    left, right = _row_parts(row)
    left_width = segs_width(left)
    right_width = segs_width(right)
    if right and width - right_width >= 4:
        budget = width - right_width - 1
    else:
        budget = width
    return max(0, left_width - budget)


def compose_row_scrolled(
    row: Row,
    width: int,
    scroll: int,
    home: str | None = None,
) -> list[Segment]:
    """Render a row with its left content scrolled by `scroll` cells."""
    if width <= 0:
        return []
    if scroll <= 0:
        return compose_row(row, width, home)
    left, right = _row_parts(row)
    right_width = segs_width(right)
    if right and width - right_width >= 4:
        left_budget = width - right_width - 1
        left_view = shift_segments(left, scroll, left_budget)
        left_width = segs_width(left_view)
        out = list(left_view)
        pad = width - left_width - right_width
        if pad > 0:
            out.append((" " * pad, "normal"))
        out.extend(right)
        return out
    left_view = shift_segments(left, scroll, width)
    left_width = segs_width(left_view)
    if left_width < width:
        left_view = list(left_view) + [(" " * (width - left_width), "normal")]
    return left_view


def compose_header(
    session_name: str,
    width: int,
    directory: str = "",
    home: str | None = None,
) -> list[Segment]:
    if width <= 0:
        return []
    left: list[Segment] = [("◆ ", "accent")]
    safe_session = _safe(session_name) if session_name else ""
    if safe_session:
        left.append((safe_session, "normal"))
    right: list[Segment] = []
    if directory:
        remaining = width - segs_width(left) - 1
        if remaining >= 4:
            compact = compact_path(_safe(directory), home, remaining)
            if compact:
                right = [(compact, "muted")]
    return layout_segments(left, right, width)


def compose_rule(width: int) -> list[Segment]:
    if width <= 0:
        return []
    return [("─" * width, "muted")]


def compose_footer(width: int) -> list[Segment]:
    return layout_segments(
        [("j/k ⏎ p pin / find q hide", "muted")], [], width
    )


def compose_input(
    prefix: str,
    text: str,
    cursor: int,
    width: int,
    style: str = "normal",
) -> tuple[list[Segment], int]:
    prefix_width = display_width(prefix)
    available = max(1, width - prefix_width)
    visible, cursor_col = input_viewport(text, cursor, available)
    segments = layout_segments(
        [(prefix, "accent"), (_safe(visible), style)], [], width
    )
    return segments, min(width - 1, prefix_width + cursor_col)


def compose_message(text: str, width: int, style: str = "muted") -> list[Segment]:
    return layout_segments([(_safe(text), style)], [], width)


def compose_error(message: str, width: int) -> list[Segment]:
    return layout_segments([("! ", "error"), (_safe(message), "normal")], [], width)
