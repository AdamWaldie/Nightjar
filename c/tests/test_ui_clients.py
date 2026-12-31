"""COLI_CLIENTS_DIR: one folder for each client. A project in a client's folder gets that client's connectors, CLAUDE.md
and skills and no other's, its notes are its own, and its commands run in a box (ui/tools.py, connectors.py, projects.py)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

UI = Path(__file__).resolve().parents[2] / "ui"
sys.path.insert(0, str(UI))
try:
    import connectors
    import projects
    import tools
finally:
    sys.path.remove(str(UI))

ROWS = [{"id": "sentinel", "name": "Sentinel", "on": True, "client": "acme", "tools": [{"name": "query", "about": "", "params": {}, "reads": True}]},
        {"id": "sentinel-2", "name": "Sentinel", "on": True, "client": "bolt", "tools": [{"name": "query", "about": "", "params": {}, "reads": True}]},
        {"id": "learn", "name": "Learn", "on": True, "tools": [{"name": "search", "about": "", "params": {}, "reads": True}]}]


class ClientsTest(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.root)
        for path in ("acme/incidents/one", "acme/.claude/skills/acme-triage", "bolt/incidents/two", "outside"):
            os.makedirs(os.path.join(self.root, "clients" if path != "outside" else "", path))
        self.clients = os.path.join(self.root, "clients")
        self.one = os.path.join(self.clients, "acme", "incidents", "one")
        Path(self.clients, "acme", "CLAUDE.md").write_text("Acme names its servers after rivers.", encoding="utf-8")
        Path(self.one, "CLAUDE.md").write_text("This incident: a phish.", encoding="utf-8")
        Path(self.clients, "acme", ".claude", "skills", "acme-triage", "SKILL.md").write_text(
            "---\nname: acme-triage\ndescription: how Acme triages\n---\n\nsteps\n", encoding="utf-8")
        env = mock.patch.dict(os.environ, {"COLI_CLIENTS_DIR": self.clients})
        env.start()
        self.addCleanup(env.stop)
        rows = mock.patch.object(connectors, "load", return_value=ROWS)
        rows.start()
        self.addCleanup(rows.stop)

    def test_a_folder_has_the_client_it_is_in(self):
        self.assertEqual(tools.clients(), ["acme", "bolt"])
        self.assertEqual(tools.client_of(self.one), "acme")
        self.assertEqual(tools.client_of(os.path.join(self.clients, "acme")), "acme")
        for folder in ("", self.clients, os.path.join(self.root, "outside"), os.path.join(self.clients, "..", "outside")):
            self.assertEqual(tools.client_of(folder), "")
        self.assertEqual(tools.check_folder(self.one), self.one)
        with self.assertRaises(ValueError):
            tools.check_folder(os.path.join(self.root, "outside"))

    def test_a_project_gets_its_clients_connectors_and_no_other(self):
        self.assertEqual(list(connectors.offered(client="acme")), ["mcp__sentinel__query"])
        self.assertEqual(list(connectors.offered(client="bolt")), ["mcp__sentinel-2__query"])
        self.assertEqual(connectors.offered(), {})                  # a chat of the page, a project without a folder
        self.assertEqual(connectors.offered(client="nobody"), {})
        self.assertEqual(connectors.schemas(client=""), [])
        with self.assertRaises(ValueError):                         # the other client's tool, named by the model
            connectors.prepare("mcp__sentinel__query", {}, None, False, "bolt")
        with self.assertRaises(ValueError):
            connectors.update({"id": "learn", "client": "nobody"})

    def test_without_clients_nothing_changes(self):
        with mock.patch.dict(os.environ, {"COLI_CLIENTS_DIR": ""}):
            self.assertEqual(len(connectors.offered()), 3)
            self.assertEqual(tools.check_folder(os.path.join(self.root, "outside")), os.path.join(self.root, "outside"))
            self.assertEqual(projects.notes_key({"id": "p1", "folder": self.one}), self.one)

    def test_the_notes_are_the_incidents_and_the_profile_is_the_clients(self):
        self.assertEqual(projects.notes_key({"id": "p1", "folder": self.one}), "p1")
        name, text = projects.folder_guide({"folder": self.one})
        self.assertEqual((name, text), ("CLAUDE.md", "Acme names its servers after rivers.\n\nThis incident: a phish."))
        self.assertNotIn("rivers", (projects.folder_guide({"folder": os.path.join(self.clients, "bolt", "incidents", "two")}) or ("", ""))[1])

    def test_a_skill_stays_with_its_client(self):
        self.assertIn("acme-triage", tools.skills().discover(tools.skill_dirs(self.one)))
        self.assertNotIn("acme-triage", tools.skills().discover(tools.skill_dirs(os.path.join(self.clients, "bolt", "incidents", "two"))))
        call = tools.save_skill({"name": "acme-hunt", "description": "d", "instructions": "i"}, self.one)
        self.assertEqual(call.risk, "guard")
        call.go(mock.Mock(keep=lambda data: "kept"))
        self.assertTrue(os.path.isfile(os.path.join(self.clients, "acme", ".claude", "skills", "acme-hunt", "SKILL.md")))
        with self.assertRaises(ValueError):
            tools.save_skill({"name": "acme-hunt", "description": "d", "instructions": "i"}, "")
        with self.assertRaises(ValueError):                         # one of everyone's: a client's copy would not be the one read
            tools.save_skill({"name": "soc-triage", "description": "d", "instructions": "i"}, self.one)

    def test_a_command_runs_in_a_box(self):
        with mock.patch.object(tools.shutil, "which", return_value="/usr/bin/bwrap"):
            words = tools.boxed("ls", self.one)
        acme = os.path.join(self.clients, "acme")
        self.assertEqual(words[-3:], ["/bin/sh", "-c", "ls"])
        hidden = [words[i + 1] for i, w in enumerate(words) if w == "--tmpfs"]
        self.assertIn(self.clients, hidden)
        self.assertIn(os.path.realpath(os.path.expanduser("~")), hidden)
        at = words.index
        self.assertEqual(words[at("--ro-bind", 3):at("--ro-bind", 3) + 3], ["--ro-bind", acme, acme])
        self.assertEqual(words[at("--bind"):at("--bind") + 3], ["--bind", self.one, self.one])
        self.assertLess(max(i for i, w in enumerate(words) if w == "--tmpfs"), at("--bind"))     # hidden first, then its own put back
        with mock.patch.object(tools.shutil, "which", return_value=None), self.assertRaises(ValueError):
            tools.popen("ls", self.one, None)
        with mock.patch.object(tools.shutil, "which", return_value="/usr/bin/bwrap"), self.assertRaises(ValueError):
            tools.boxed("ls", os.path.join(self.root, "outside"))


if __name__ == "__main__":
    unittest.main()
