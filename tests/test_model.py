import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import model  # noqa: E402


def make_pane(
    pane_id,
    session_id,
    session_name,
    window_id,
    window_index,
    window_name,
    pane_index=0,
    command="zsh",
    pane_name="",
    agent="",
    status="",
    title="",
    pane_title="",
    opened_age=None,
    active=True,
    pid=100,
):
    return model.Pane(
        id=pane_id,
        index=pane_index,
        active=active,
        command=command,
        cwd="/tmp",
        pid=pid,
        dead=False,
        agent_opt=agent,
        status_opt=status,
        sidebar=False,
        return_pane="",
        session_id=session_id,
        session_name=session_name,
        session_attached=True,
        window_id=window_id,
        window_index=window_index,
        window_name=window_name,
        window_active=True,
        window_flags="",
        window_zoomed=False,
        pane_name=pane_name,
        session_opt=title,
        pane_title=pane_title,
        opened_age=opened_age,
    )


def make_snapshot():
    panes = [
        make_pane("@10", "$1", "dev", "@1", 1, "editor", 0, "vim"),
        make_pane(
            "@11",
            "$1",
            "dev",
            "@2",
            2,
            "agents",
            0,
            "zsh",
            agent="claude",
            status="running",
        ),
        make_pane("@12", "$2", "work", "@3", 1, "logs", 0, "tail"),
    ]
    return model.build_snapshot(panes)


class FieldSeparatorTests(unittest.TestCase):
    def test_separator_is_not_escaped_by_tmux_formats(self):
        # tmux 3.4+ escapes non-tab control characters in format output.
        self.assertEqual(model.SEP, "\t")

    def test_pane_title_with_separator_does_not_shift_fields(self):
        values = [
            "$1",
            "dev",
            "1",
            "@1",
            "1",
            "editor",
            "1",
            "",
            "0",
            "%1",
            "0",
            "1",
            "zsh",
            "/tmp",
            "123",
            "0",
            "",
            "",
            "",
            "",
            "",
            "",
            "title\twith\ttabs",
        ]
        panes = model.parse_panes_output(model.SEP.join(values))
        self.assertEqual(len(panes), 1)
        self.assertEqual(panes[0].id, "%1")
        self.assertEqual(panes[0].window_name, "editor")
        self.assertEqual(panes[0].pane_title, "title with tabs")


class PaneNameTests(unittest.TestCase):
    def test_parse_custom_pane_name(self):
        values = [
            "$1",
            "dev",
            "1",
            "@1",
            "1",
            "editor",
            "1",
            "",
            "0",
            "%1",
            "0",
            "1",
            "zsh",
            "/tmp",
            "123",
            "0",
            "",
            "",
            "",
            "",
            "My Shell",
            "Fixing tests",
            "OC | Agents view for tmux panes",
        ]
        panes = model.parse_panes_output(model.SEP.join(values))
        self.assertEqual(len(panes), 1)
        self.assertEqual(panes[0].pane_name, "My Shell")
        self.assertEqual(panes[0].session_opt, "Fixing tests")
        self.assertEqual(panes[0].pane_title, "OC | Agents view for tmux panes")

    def test_custom_pane_name_overrides_command(self):
        pane = make_pane(
            "@10", "$1", "dev", "@1", 1, "editor", pane_name="notes"
        )
        self.assertEqual(model.pane_display_title(pane), "notes")
        pane.pane_name = ""
        self.assertEqual(model.pane_display_title(pane), "zsh")


class FuzzyFilterTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = make_snapshot()
        sessions, windows = model.initial_expansion(self.snapshot)
        self.rows = model.build_rows(
            self.snapshot,
            sessions,
            windows,
            own_session_id="$1",
            own_window_id="@1",
            home="/tmp",
            pinned_ids=["@2"],
        )

    def test_fuzzy_token_subsequence(self):
        self.assertTrue(model.fuzzy_match("edt", "editor"))
        self.assertTrue(model.fuzzy_match("dev edit", "dev 1 editor"))
        self.assertTrue(model.fuzzy_match("", "anything"))
        self.assertFalse(model.fuzzy_match("edz", "editor"))

    def test_filter_finds_window_and_dims_ancestor(self):
        rows = model.filter_rows(self.rows, "edit")
        by_key = {row.key: row for row in rows}
        self.assertIn("w:@1", by_key)
        self.assertIn("s:$1", by_key)
        self.assertTrue(by_key["s:$1"].context_only)
        self.assertFalse(model.is_selectable(by_key["s:$1"]))
        self.assertTrue(model.is_selectable(by_key["w:@1"]))
        self.assertNotIn("p:@10", by_key)

    def test_filter_finds_pane_by_agent_badge(self):
        rows = model.filter_rows(self.rows, "claude")
        direct = [row for row in rows if not row.context_only]
        self.assertEqual([row.key for row in direct], ["p:@11", "a:@11"])
        by_key = {row.key: row for row in rows}
        self.assertTrue(by_key["w:@2"].context_only)
        self.assertTrue(by_key["s:$1"].context_only)

    def test_filter_searches_pinned_session_context(self):
        rows = model.filter_rows(self.rows, "dev")
        keys = [row.key for row in rows]
        self.assertIn("pin:@2", keys)
        self.assertIn("s:$1", keys)
        self.assertTrue(all(model.is_selectable(row) for row in rows))

    def test_filter_no_matches(self):
        self.assertEqual(model.filter_rows(self.rows, "zzzz"), [])


class PinnedReorderTests(unittest.TestCase):
    def test_reorders_visible_neighbors(self):
        pinned = ["@1", "@hidden", "@2", "@3"]
        result = model.reorder_pinned_ids(pinned, ["@1", "@2", "@3"], "@1", 1)
        self.assertEqual(result, ["@2", "@hidden", "@1", "@3"])

        result = model.reorder_pinned_ids(pinned, ["@1", "@2", "@3"], "@3", -1)
        self.assertEqual(result, ["@1", "@hidden", "@3", "@2"])

    def test_boundaries_and_unknown_are_noops(self):
        pinned = ["@1", "@2"]
        self.assertEqual(
            model.reorder_pinned_ids(pinned, ["@1", "@2"], "@1", -1), pinned
        )
        self.assertEqual(
            model.reorder_pinned_ids(pinned, ["@1", "@2"], "@2", 1), pinned
        )
        self.assertEqual(
            model.reorder_pinned_ids(pinned, ["@1", "@2"], "@9", 1), pinned
        )


class InputViewportTests(unittest.TestCase):
    def test_short_text_does_not_scroll(self):
        self.assertEqual(model.input_viewport("abc", 2, 10), ("abc", 2))

    def test_cursor_stays_inside_width(self):
        for width in range(1, 8):
            for text in ("", "abc", "abcdefghij"):
                for cursor in range(len(text) + 1):
                    visible, col = model.input_viewport(text, cursor, width)
                    self.assertGreaterEqual(col, 0)
                    self.assertLess(col, width)
                    self.assertIsInstance(visible, str)


class SessionBranchTests(unittest.TestCase):
    def test_session_directory_uses_active_window_active_pane(self):
        pane_old = make_pane(
            "@20", "$1", "dev", "@4", 1, "old", 0, "zsh"
        )
        pane_old.cwd = "/repo/old"
        pane_old.window_active = False
        pane_new = make_pane(
            "@21", "$1", "dev", "@5", 2, "new", 0, "zsh"
        )
        pane_new.cwd = "/repo/new"
        snapshot = model.build_snapshot([pane_old, pane_new])
        session = snapshot.sessions[0]
        self.assertEqual(model.session_directory(session), "/repo/new")

    def test_session_directory_falls_back_without_active_window(self):
        pane = make_pane("@22", "$1", "dev", "@6", 1, "only", 0, "zsh")
        pane.cwd = "/repo/only"
        pane.window_active = False
        snapshot = model.build_snapshot([pane])
        self.assertEqual(
            model.session_directory(snapshot.sessions[0]), "/repo/only"
        )

    def test_build_rows_adds_branch_row_below_session(self):
        snapshot = make_snapshot()
        sessions, windows = model.initial_expansion(snapshot)
        rows = model.build_rows(
            snapshot,
            sessions,
            windows,
            session_branches={"$1": "feature/x", "$2": "main"},
        )
        by_key = {row.key: row for row in rows}
        self.assertEqual(by_key["s:$1"].branch, "feature/x")
        self.assertEqual(by_key["s:$2"].branch, "main")
        self.assertEqual(by_key["w:@1"].branch, "")
        self.assertEqual(by_key["p:@10"].branch, "")
        keys = [row.key for row in rows]
        self.assertEqual(keys[keys.index("s:$1") + 1], "b:$1")
        branch_row = by_key["b:$1"]
        self.assertEqual(branch_row.kind, "branch")
        self.assertEqual(branch_row.title, "feature/x")
        self.assertFalse(model.is_selectable(branch_row))

    def test_branch_row_shown_when_session_folded(self):
        snapshot = make_snapshot()
        rows = model.build_rows(
            snapshot,
            set(),
            set(),
            session_branches={"$1": "feature/x"},
        )
        by_key = {row.key: row for row in rows}
        self.assertIn("b:$1", by_key)
        self.assertNotIn("w:@1", by_key)

    def test_filter_matches_session_branch(self):
        snapshot = make_snapshot()
        sessions, windows = model.initial_expansion(snapshot)
        rows = model.build_rows(
            snapshot,
            sessions,
            windows,
            session_branches={"$1": "feature/x", "$2": "main"},
        )
        filtered = model.filter_rows(rows, "feature")
        direct = [row.key for row in filtered if model.is_selectable(row)]
        self.assertEqual(direct, ["s:$1"])
        by_key = {row.key: row for row in filtered}
        self.assertIn("b:$1", by_key)
        self.assertTrue(by_key["b:$1"].context_only)

    def test_session_row_keeps_window_count_without_branch(self):
        row = model.Row(
            kind="session",
            key="s:$1",
            session_id="$1",
            window_id=None,
            pane_id=None,
            depth=0,
            index="",
            title="dev",
            expandable=True,
            expanded=True,
            active=True,
            window_count=2,
            branch="feature/very-long-branch-name",
        )
        segments = model.compose_row(row, 27)
        text = "".join(part for part, _ in segments)
        self.assertTrue(text.startswith("▾ dev"))
        self.assertTrue(text.endswith("2w"))
        self.assertNotIn("⎇", text)

    def test_branch_row_is_right_aligned_and_truncated(self):
        row = model.Row(
            kind="branch",
            key="b:$1",
            session_id="$1",
            window_id=None,
            pane_id=None,
            depth=1,
            index="",
            title="feature/very-long-branch-name",
            branch="feature/very-long-branch-name",
        )
        segments = model.compose_row(row, 16)
        text = "".join(part for part, _ in segments)
        self.assertEqual(model.display_width(text), 16)
        self.assertTrue(text.startswith("⎇ "))
        self.assertIn("…", text)
        self.assertNotIn("2w", text)

    def test_branch_row_uses_available_width(self):
        row = model.Row(
            kind="branch",
            key="b:$1",
            session_id="$1",
            window_id=None,
            pane_id=None,
            depth=1,
            index="",
            title="main",
            branch="main",
        )
        segments = model.compose_row(row, 27)
        text = "".join(part for part, _ in segments)
        self.assertEqual(text, " " * 21 + "⎇ main")

    def test_long_branch_row_can_scroll_to_end(self):
        row = model.Row(
            kind="branch",
            key="b:$1",
            session_id="$1",
            window_id=None,
            pane_id=None,
            depth=1,
            index="",
            title="feature/very-long-branch-name",
            branch="feature/very-long-branch-name",
        )
        width = 16
        extent = model.row_scroll_extent(row, width)
        self.assertEqual(
            extent,
            model.display_width("⎇ feature/very-long-branch-name") - width,
        )
        end = "".join(
            text
            for text, _ in model.compose_row_scrolled(row, width, extent)
        )
        self.assertEqual(model.display_width(end), width)
        self.assertEqual(end.rstrip(), "long-branch-name")


class PinnedAlignmentTests(unittest.TestCase):
    def _row(self, **kwargs):
        values = dict(
            kind="pinned",
            key="pin:@1",
            session_id="$1",
            window_id="@1",
            pane_id=None,
            depth=0,
            index="0",
            title="editor",
            context="dev",
        )
        values.update(kwargs)
        return model.Row(**values)

    def test_pinned_context_is_right_aligned(self):
        row = self._row()
        text = "".join(
            part for part, _ in model.compose_row(row, 27)
        )
        self.assertEqual(model.display_width(text), 27)
        self.assertTrue(text.startswith("★ 0 editor"))
        self.assertTrue(text.endswith("dev"))

    def test_pinned_indicators_stay_left_of_right_aligned_context(self):
        row = self._row(bell=True, zoomed=True)
        text = "".join(
            part for part, _ in model.compose_row(row, 27)
        )
        self.assertEqual(model.display_width(text), 27)
        self.assertTrue(text.endswith("dev"))
        self.assertLess(text.index("!"), text.index("Z"))
        self.assertLess(text.index("Z"), text.rindex("dev"))

    def test_pinned_long_title_truncates_before_right_aligned_context(self):
        row = self._row(title="a-very-long-window-title-name")
        text = "".join(
            part for part, _ in model.compose_row(row, 20)
        )
        self.assertEqual(model.display_width(text), 20)
        self.assertTrue(text.endswith("dev"))
        self.assertIn("…", text)


class AgentSessionFallbackTests(unittest.TestCase):
    def test_strips_common_agent_title_prefixes(self):
        self.assertEqual(
            model.session_name_from_pane_title("OC | Agents view for tmux panes"),
            "Agents view for tmux panes",
        )
        self.assertEqual(
            model.session_name_from_pane_title("π > yas"), "yas"
        )
        self.assertEqual(
            model.session_name_from_pane_title("Plain title"), "Plain title"
        )
        self.assertEqual(
            model.session_name_from_pane_title("A | B | something"),
            "A | B | something",
        )

    def test_agent_pane_uses_pane_title_when_no_explicit_session(self):
        pane = make_pane(
            "@20", "$1", "dev", "@1", 1, "agents",
            command="opencode", agent="opencode",
            pane_title="OC | Agents view for tmux panes",
        )
        self.assertEqual(
            model.pane_session_name(pane), "Agents view for tmux panes"
        )

    def test_explicit_session_overrides_pane_title(self):
        pane = make_pane(
            "@20", "$1", "dev", "@1", 1, "agents",
            command="opencode", agent="opencode",
            title="Explicit name",
            pane_title="OC | Agents view for tmux panes",
        )
        self.assertEqual(model.pane_session_name(pane), "Explicit name")

    def test_non_agent_pane_ignores_pane_title(self):
        pane = make_pane(
            "@20", "$1", "dev", "@1", 1, "editor",
            pane_title="jmds-MacBook-Pro.local",
        )
        self.assertEqual(model.pane_session_name(pane), "")

    def test_agents_and_session_rows_use_pane_title_fallback(self):
        panes = [
            make_pane(
                "@20", "$1", "dev", "@1", 1, "agents",
                command="opencode", agent="opencode",
                pane_title="OC | Agents view for tmux panes",
                opened_age=10,
            ),
            make_pane(
                "@21", "$1", "dev", "@2", 2, "editor",
                pane_title="jmds-MacBook-Pro.local",
            ),
        ]
        snapshot = model.build_snapshot(panes)
        sessions, windows = model.initial_expansion(snapshot)
        rows = model.build_rows(snapshot, sessions, windows)
        by_key = {row.key: row for row in rows}
        self.assertEqual(
            by_key["sn:@20"].title, "Agents view for tmux panes"
        )
        self.assertNotIn("sn:@21", by_key)
        self.assertEqual(
            by_key["a:@20"].agent_session, "Agents view for tmux panes"
        )
        self.assertEqual(
            by_key["sna:@20"].title, "Agents view for tmux panes"
        )


class RowScrollTests(unittest.TestCase):
    def test_long_agent_session_row_scrolls_to_end(self):
        panes = [
            make_pane(
                "@30", "$1", "dev", "@1", 1, "agents",
                agent="opencode", title="Agents view for tmux panes",
                opened_age=10,
            )
        ]
        snapshot = model.build_snapshot(panes)
        sessions, windows = model.initial_expansion(snapshot)
        rows = model.build_rows(snapshot, sessions, windows)
        agent = next(row for row in rows if row.kind == "agent")
        self.assertEqual(model.row_scroll_extent(agent, 20), 0)
        agent_row_text = "".join(
            text for text, _ in model.compose_row(agent, 20)
        )
        self.assertTrue(agent_row_text.endswith("dev"))
        session_row = next(row for row in rows if row.key == "sna:@30")
        width = 20
        extent = model.row_scroll_extent(session_row, width)
        self.assertGreater(extent, 0)
        start = "".join(
            text for text, _ in model.compose_row(session_row, width)
        )
        end = "".join(
            text
            for text, _ in model.compose_row_scrolled(
                session_row, width, extent
            )
        )
        middle = "".join(
            text
            for text, _ in model.compose_row_scrolled(
                session_row, width, extent // 2
            )
        )
        self.assertEqual(model.display_width(start), width)
        self.assertEqual(model.display_width(middle), width)
        self.assertEqual(model.display_width(end), width)
        self.assertIn("panes", end)
        self.assertNotIn("panes", start)

    def test_session_name_row_scrolls_to_end(self):
        row = model.Row(
            kind="session_name",
            key="sn:@30",
            session_id="$1",
            window_id="@1",
            pane_id="@30",
            depth=3,
            index="",
            title="Agents view for tmux panes",
        )
        width = 16
        extent = model.row_scroll_extent(row, width)
        self.assertEqual(
            extent, model.display_width("      Agents view for tmux panes") - width
        )
        end = "".join(
            text
            for text, _ in model.compose_row_scrolled(row, width, extent)
        )
        self.assertEqual(model.display_width(end), width)
        self.assertEqual(end.rstrip(), "w for tmux panes")

    def test_short_row_has_no_scroll_extent(self):
        row = model.Row(
            kind="session_name",
            key="sn:@30",
            session_id="$1",
            window_id="@1",
            pane_id="@30",
            depth=3,
            index="",
            title="short",
        )
        self.assertEqual(model.row_scroll_extent(row, 27), 0)


class ProcessTimeTests(unittest.TestCase):
    def test_parse_etime_formats(self):
        self.assertEqual(model.parse_etime("05:06"), 306)
        self.assertEqual(model.parse_etime("1:02:03"), 3723)
        self.assertEqual(model.parse_etime("1-02:03:04"), 93784)
        self.assertIsNone(model.parse_etime("bogus"))
        self.assertIsNone(model.parse_etime(""))

    def test_parse_process_table_reads_etime_and_args(self):
        output = "\n".join(
            [
                " 10 1 05:06 /usr/bin/claude",
                " 11 1 1-02:03:04 node server.js",
                "bad line",
            ]
        )
        procs = model.parse_process_table(output)
        self.assertEqual(procs[10].age, 306)
        self.assertEqual(procs[10].args, "/usr/bin/claude")
        self.assertEqual(procs[11].age, 93784)
        self.assertEqual(procs[11].args, "node server.js")
        self.assertNotIn(0, procs)

    def test_assign_pane_ages_uses_pane_root_pid(self):
        pane_known = make_pane("@10", "$1", "dev", "@1", 1, "a", pid=200)
        pane_unknown = make_pane("@11", "$1", "dev", "@1", 1, "b", pid=999)
        procs = {200: model.Proc(pid=200, ppid=1, args="zsh", age=42)}
        model.assign_pane_ages([pane_known, pane_unknown], procs)
        self.assertEqual(pane_known.opened_age, 42)
        self.assertIsNone(pane_unknown.opened_age)


class AgentTitleRowTests(unittest.TestCase):
    def _rows(self, panes, pinned_ids=(), expanded=True):
        snapshot = model.build_snapshot(panes)
        sessions, windows = model.initial_expansion(snapshot)
        if not expanded:
            sessions, windows = set(), set()
        return model.build_rows(
            snapshot,
            sessions,
            windows,
            pinned_ids=pinned_ids,
        )

    def test_title_row_below_pane_is_muted_and_not_selectable(self):
        panes = [
            make_pane(
                "@10", "$1", "dev", "@1", 1, "editor",
                agent="claude", title="Fixing tests",
            ),
            make_pane("@11", "$1", "dev", "@1", 1, "editor"),
        ]
        rows = self._rows(panes)
        keys = [row.key for row in rows]
        self.assertEqual(keys[keys.index("p:@10") + 1], "sn:@10")
        self.assertNotIn("sn:@11", keys)
        title_row = next(row for row in rows if row.key == "sn:@10")
        self.assertEqual(title_row.kind, "session_name")
        self.assertFalse(model.is_selectable(title_row))
        segments = model.compose_row(title_row, 20)
        text = "".join(part for part, _ in segments)
        self.assertTrue(text.startswith("      Fixing tests"))
        self.assertLessEqual(model.display_width(text), 20)

    def test_title_row_hidden_when_window_folded(self):
        panes = [
            make_pane(
                "@10", "$1", "dev", "@1", 1, "editor", title="Fixing tests"
            )
        ]
        rows = self._rows(panes, expanded=False)
        self.assertNotIn("sn:@10", [row.key for row in rows])

    def test_pinned_row_uses_active_pane_title(self):
        panes = [
            make_pane(
                "@10", "$1", "dev", "@1", 1, "agents",
                agent="claude", title="Inactive task", active=False,
            ),
            make_pane(
                "@11", "$1", "dev", "@1", 1, "agents",
                agent="codex", title="Active task", active=True,
            ),
        ]
        rows = self._rows(panes, pinned_ids=["@1"])
        by_key = {row.key: row for row in rows}
        self.assertEqual(by_key["pin:@1"].agent_session, "Active task")
        keys = [row.key for row in rows]
        self.assertEqual(keys[keys.index("pin:@1") + 1], "snw:@1")
        self.assertEqual(by_key["snw:@1"].title, "Active task")
        self.assertFalse(model.is_selectable(by_key["snw:@1"]))

    def test_pinned_title_omitted_without_title(self):
        panes = [make_pane("@10", "$1", "dev", "@1", 1, "editor")]
        rows = self._rows(panes, pinned_ids=["@1"])
        self.assertNotIn("snw:@1", [row.key for row in rows])

    def test_filter_matches_pane_title_and_keeps_title_row(self):
        panes = [
            make_pane(
                "@10", "$1", "dev", "@1", 1, "editor",
                agent="claude", title="Fixing tests",
            )
        ]
        rows = self._rows(panes)
        filtered = model.filter_rows(rows, "fixing")
        by_key = {row.key: row for row in filtered}
        self.assertIn("p:@10", by_key)
        self.assertIn("sn:@10", by_key)
        self.assertTrue(by_key["sn:@10"].context_only)
        self.assertFalse(model.is_selectable(by_key["sn:@10"]))

    def test_filter_matches_pinned_title_and_keeps_title_row(self):
        panes = [
            make_pane(
                "@10", "$1", "dev", "@1", 1, "editor",
                agent="claude", title="Reviewing PR",
            )
        ]
        rows = self._rows(panes, pinned_ids=["@1"])
        filtered = model.filter_rows(rows, "reviewing")
        by_key = {row.key: row for row in filtered}
        self.assertIn("pin:@1", by_key)
        self.assertIn("snw:@1", by_key)
        self.assertFalse(model.is_selectable(by_key["snw:@1"]))


class AgentsSectionTests(unittest.TestCase):
    def _rows(self, panes):
        snapshot = model.build_snapshot(panes)
        sessions, windows = model.initial_expansion(snapshot)
        return model.build_rows(snapshot, sessions, windows)

    def test_agents_section_below_sessions_ordered_by_recent_pane(self):
        panes = [
            make_pane(
                "@10", "$1", "dev", "@1", 1, "old",
                agent="claude", title="Old task", opened_age=300,
            ),
            make_pane(
                "@11", "$1", "dev", "@2", 2, "new",
                agent="codex", title="New task", opened_age=10,
            ),
            make_pane("@12", "$1", "dev", "@3", 3, "shell"),
        ]
        rows = self._rows(panes)
        keys = [row.key for row in rows]
        by_key = {row.key: row for row in rows}
        self.assertIn("heading:agents", keys)
        agent_keys = [row.key for row in rows if row.kind == "agent"]
        self.assertEqual(agent_keys, ["a:@11", "a:@10"])
        self.assertGreater(keys.index("heading:agents"), keys.index("s:$1"))
        newer = next(row for row in rows if row.key == "a:@11")
        self.assertEqual(newer.badge.label, "codex")
        self.assertEqual(newer.agent_session, "New task")
        self.assertEqual(newer.title, "")
        self.assertEqual(newer.context, "dev")
        self.assertEqual(newer.pane_id, "@11")
        self.assertEqual(newer.window_id, "@2")
        self.assertTrue(model.is_selectable(newer))
        self.assertEqual(keys[keys.index("a:@11") + 1], "sna:@11")
        session_row = by_key["sna:@11"]
        self.assertEqual(session_row.title, "New task")
        self.assertEqual(session_row.depth, 1)
        self.assertFalse(model.is_selectable(session_row))

    def test_pane_order_overrides_opened_age(self):
        panes = [
            make_pane(
                "@10", "$1", "dev", "@1", 1, "old",
                agent="claude", opened_age=300,
            ),
            make_pane(
                "@11", "$1", "dev", "@2", 2, "new",
                agent="codex", opened_age=10,
            ),
            make_pane(
                "@12", "$1", "dev", "@3", 3, "shell",
                opened_age=1,
            ),
        ]
        snapshot = model.build_snapshot(panes)
        sessions, windows = model.initial_expansion(snapshot)
        rows = model.build_rows(
            snapshot, sessions, windows, pane_order=["%99", "@12", "@10"]
        )
        self.assertEqual(
            [row.key for row in rows if row.kind == "agent"],
            ["a:@10", "a:@11"],
        )

    def test_bump_pane_order_moves_to_front(self):
        self.assertEqual(
            model.bump_pane_order(["@1", "@2", "@3"], "@3"),
            ["@3", "@1", "@2"],
        )
        self.assertEqual(
            model.bump_pane_order(["@1", "@2"], "@1"), ["@1", "@2"]
        )
        self.assertEqual(model.bump_pane_order(["@1"], ""), ["@1"])

    def test_missing_age_sorts_last(self):
        panes = [
            make_pane(
                "@10", "$1", "dev", "@1", 1, "a",
                agent="claude", opened_age=None,
            ),
            make_pane(
                "@11", "$1", "dev", "@2", 2, "b",
                agent="codex", opened_age=100,
            ),
        ]
        rows = self._rows(panes)
        self.assertEqual(
            [row.key for row in rows if row.kind == "agent"],
            ["a:@11", "a:@10"],
        )

    def test_agents_placeholder_when_none(self):
        panes = [make_pane("@10", "$1", "dev", "@1", 1, "shell")]
        rows = self._rows(panes)
        by_key = {row.key: row for row in rows}
        self.assertIn("heading:agents", by_key)
        self.assertEqual(by_key["placeholder:agents"].title, "None")
        self.assertFalse(model.is_selectable(by_key["placeholder:agents"]))

    def test_agent_row_rendering_and_filter(self):
        panes = [
            make_pane(
                "@10", "$1", "dev", "@1", 1, "agents",
                agent="claude", status="working", title="Fixing tests",
                opened_age=20,
            )
        ]
        rows = self._rows(panes)
        by_key = {row.key: row for row in rows}
        agent = by_key["a:@10"]
        text = "".join(part for part, _ in model.compose_row(agent, 27))
        self.assertTrue(text.startswith("● claude"))
        self.assertTrue(text.endswith("dev"))
        self.assertNotIn("Fixing tests", text)
        self.assertLessEqual(model.display_width(text), 27)
        session_text = "".join(
            part for part, _ in model.compose_row(by_key["sna:@10"], 27)
        )
        self.assertTrue(session_text.startswith("  Fixing tests"))
        filtered = model.filter_rows(rows, "fixing")
        direct = [row for row in filtered if not row.context_only]
        self.assertEqual([row.key for row in direct], ["p:@10", "a:@10"])
        filtered_by_key = {row.key: row for row in filtered}
        self.assertTrue(filtered_by_key["sna:@10"].context_only)


if __name__ == "__main__":
    unittest.main()
