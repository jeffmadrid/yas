import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import gitbranch  # noqa: E402


class FakeRunner:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, args, timeout, cancel):
        self.calls.append(list(args))
        if not self.responses:
            return (128, "", "")
        return self.responses.pop(0)


class LookupBranchTests(unittest.TestCase):
    def test_normal_branch_uses_symbolic_ref(self):
        runner = FakeRunner([(0, "main\n", "")])
        ok, branch = gitbranch.lookup_branch("/repo", runner=runner)
        self.assertTrue(ok)
        self.assertEqual(branch, "main")
        self.assertEqual(len(runner.calls), 1)
        self.assertIn("symbolic-ref", runner.calls[0])

    def test_unborn_branch_keeps_name(self):
        runner = FakeRunner([(0, "feature/new\n", "")])
        ok, branch = gitbranch.lookup_branch("/repo", runner=runner)
        self.assertEqual((ok, branch), (True, "feature/new"))

    def test_detached_head_falls_back_to_short_sha(self):
        runner = FakeRunner([(1, "", ""), (0, "abc1234\n", "")])
        ok, branch = gitbranch.lookup_branch("/repo", runner=runner)
        self.assertEqual((ok, branch), (True, "abc1234"))
        self.assertIn("rev-parse", runner.calls[1])

    def test_not_a_repo_returns_empty_branch(self):
        runner = FakeRunner([(128, "", "fatal"), (128, "", "fatal")])
        ok, branch = gitbranch.lookup_branch("/tmp", runner=runner)
        self.assertEqual((ok, branch), (True, ""))

    def test_timeout_is_incomplete(self):
        runner = FakeRunner([None])
        ok, branch = gitbranch.lookup_branch("/slow", runner=runner)
        self.assertEqual((ok, branch), (False, ""))
        self.assertEqual(len(runner.calls), 1)

    def test_empty_directory_is_skipped(self):
        runner = FakeRunner([])
        self.assertEqual(
            gitbranch.lookup_branch("", runner=runner), (True, "")
        )
        self.assertEqual(runner.calls, [])


def wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


class BranchPollerTests(unittest.TestCase):
    def test_polls_targets_and_drops_removed_paths(self):
        calls = []

        def lookup(path):
            calls.append(path)
            return True, f"b-{Path(path).name}"

        poller = gitbranch.BranchPoller(refresh=0.03, lookup=lookup)
        poller.start()
        try:
            poller.set_targets(["/repo/a", "/repo/b", "  "])
            self.assertTrue(
                wait_for(
                    lambda: poller.branch_for("/repo/a") == "b-a"
                    and poller.branch_for("/repo/b") == "b-b"
                )
            )
            poller.set_targets(["/repo/a"])
            self.assertEqual(poller.branch_for("/repo/b"), "")
            self.assertTrue(wait_for(lambda: calls.count("/repo/a") >= 2))
        finally:
            poller.close()

    def test_timeout_keeps_previous_branch(self):
        state = {"result": (True, "main"), "calls": 0}

        def lookup(path):
            state["calls"] += 1
            return state["result"]

        poller = gitbranch.BranchPoller(refresh=0.02, lookup=lookup)
        poller.start()
        try:
            poller.set_targets(["/repo"])
            self.assertTrue(wait_for(lambda: poller.branch_for("/repo") == "main"))
            state["result"] = (False, "")
            before = state["calls"]
            self.assertTrue(wait_for(lambda: state["calls"] > before))
            time.sleep(0.05)
            self.assertEqual(poller.branch_for("/repo"), "main")
            state["result"] = (True, "")
            self.assertTrue(wait_for(lambda: poller.branch_for("/repo") == ""))
        finally:
            poller.close()

    def test_close_stops_worker(self):
        poller = gitbranch.BranchPoller(
            refresh=0.02, lookup=lambda path: (True, "main")
        )
        poller.start()
        poller.set_targets(["/repo"])
        self.assertTrue(wait_for(lambda: poller.branch_for("/repo") == "main"))
        poller.close()
        self.assertFalse(poller._thread.is_alive())


if __name__ == "__main__":
    unittest.main()
