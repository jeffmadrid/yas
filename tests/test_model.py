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
):
    return model.Pane(
        id=pane_id,
        index=pane_index,
        active=True,
        command=command,
        cwd="/tmp",
        pid=100,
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
        ]
        panes = model.parse_panes_output(model.SEP.join(values))
        self.assertEqual(len(panes), 1)
        self.assertEqual(panes[0].pane_name, "My Shell")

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
        self.assertEqual([row.key for row in direct], ["p:@11"])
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

    def test_branch_row_is_indented_and_truncated(self):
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
        self.assertLessEqual(model.display_width(text), 16)
        self.assertTrue(text.startswith("  ⎇ "))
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
        self.assertEqual(text.rstrip(), "  ⎇ main")


if __name__ == "__main__":
    unittest.main()
