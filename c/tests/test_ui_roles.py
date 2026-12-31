"""ui/roles.py: on a team's server a role decides what the page does; without roles nothing is held back"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ui"))
import connectors  # noqa: E402
import gitwork  # noqa: E402
import plugins  # noqa: E402
import roles  # noqa: E402
import schedule  # noqa: E402
import tools  # noqa: E402

POLICY = {"analyst": {"can": ["commands", "soc"], "effort": "medium", "tokens": 4000}, "lead": {"can": ["connectors"], "effort": "high"},
          "everyone": {"tokens": 1000, "threads": 2}}


class RolesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = str(Path(tmp.name) / "roles.json")
        self.addCleanup(lambda: (setattr(roles, "POLICY", None), roles.NOW.update(roles=[], user="")))
        roles.NOW.update(roles=[], user="")
        roles.start(json.dumps(POLICY), self.file, "k" * 40)

    def names(self):
        return {t["function"]["name"] for t in tools.schemas("/tmp", True, True)}

    def test_no_roles_no_limits(self):
        roles.start("", self.file, "")
        self.assertTrue(all(roles.can(p) for p in roles.POWERS))
        self.assertEqual(roles.cap({"max_tokens": 10 ** 6, "reasoning_effort": "xhigh"}), {"max_tokens": 10 ** 6, "reasoning_effort": "xhigh"})
        self.assertIn("run_command", self.names())
        self.assertIsNone(roles.facts()["can"])

    def test_powers_add_up_and_the_largest_limit_counts(self):
        roles.seen("stranger, bad role!", "kim")
        self.assertEqual(roles.facts(), {"user": "kim", "roles": ["stranger"], "admin": False, "space": "", "spaces": False, "can": []})
        self.assertEqual((roles.limit("tokens"), roles.limit("threads"), roles.limit("effort")), (1000, 2, None))
        self.assertFalse({"run_command", "read_output", "stop_command"} & self.names())
        self.assertIn("write_file", self.names())
        self.assertFalse(set(tools.soctools.NAMES) & self.names())
        for refused in (lambda: tools.popen("true", "/tmp", None), lambda: gitwork.run("/tmp", "status"), lambda: plugins.add({"id": "x"}),
                        lambda: schedule.save({}, dry=True), lambda: connectors.link_of("x"), lambda: tools.prepare("run_command", {"command": "id"}, "/tmp", True, True)):
            with self.assertRaises((roles.Refused, ValueError)):
                refused()
        with self.assertRaises(roles.Refused):
            tools.popen("true", "/tmp", None)
        with self.assertRaises(roles.Refused):      # a file among this page's own, or in the home folder, would be a command
            tools.check_folder(str(Path.home() / "x"))
        with self.assertRaises(roles.Refused):
            tools.write_file({"path": ".gitconfig", "content": "x"}, str(Path.home()))
        self.assertEqual(tools.check_folder(str(Path(self.file).parent)), str(Path(self.file).parent.resolve()))
        self.assertEqual(connectors.offered(), {})
        roles.seen("analyst,lead,admin", "alex")
        self.assertEqual(roles.facts()["can"], ["commands", "connectors", "soc"])
        self.assertTrue(roles.facts()["admin"])
        self.assertEqual((roles.limit("tokens"), roles.limit("effort")), (4000, "high"))
        self.assertIn("run_command", self.names())
        self.assertEqual(roles.cap({"max_completion_tokens": 9000, "reasoning_effort": "xhigh", "thinking_budget": 50000}),
                         {"max_completion_tokens": 4000, "reasoning_effort": "high", "thinking_budget": 8192})
        self.assertEqual(roles.cap({})["max_tokens"], 4000)
        self.assertEqual(roles.cap({"max_tokens": 5, "enable_thinking": False}), {"max_tokens": 5, "enable_thinking": False})

    def test_the_roles_last_seen_are_kept_and_cannot_be_written_by_the_person(self):
        roles.seen("analyst", "alex")
        roles.NOW.update(roles=[], user="")
        roles.start(json.dumps(POLICY), self.file, "k" * 40)
        self.assertTrue(roles.can("commands"))
        Path(self.file).write_text(Path(self.file).read_text().replace("analyst", "lead"))
        roles.NOW.update(roles=[], user="")
        roles.start(json.dumps(POLICY), self.file, "k" * 40)
        self.assertFalse(roles.can("commands") or roles.can("connectors"))

    def test_a_policy_that_is_wrong_is_refused(self):
        for bad in ({"a": {"can": ["all"]}}, {"a b": {}}, {"a": {"tokens": 0}}, {"a": {"effort": "huge"}}, {"a": {"models": []}}, []):
            with self.assertRaises(ValueError, msg=bad):
                roles.check(bad)


if __name__ == "__main__":
    unittest.main()
