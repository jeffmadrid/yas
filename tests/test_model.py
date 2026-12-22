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


if __name__ == "__main__":
    unittest.main()
