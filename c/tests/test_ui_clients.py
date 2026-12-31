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
    import apimodels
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

    def test_a_clients_data_goes_to_no_service_outside(self):
        rows = [{"id": n, "name": n, "base": base, "key": "k", "models": ["m"]} for n, base in (
            ("claude", "https://api.anthropic.com/v1"), ("named", "https://10.example.com/v1"), ("own", "http://10.0.0.5:8000/v1"), ("here", "http://localhost:8000/v1"))]
        with mock.patch.object(apimodels, "load", return_value=rows), mock.patch.object(apimodels, "store") as store:
            for n in ("claude", "named"):
                with self.assertRaises(ValueError):       # one added before the clients were
                    apimodels.outgoing({"model": "api:%s/m" % n, "messages": []})
                with self.assertRaises(ValueError):
                    projects.set_models({}, {"model": "api:%s/m" % n})
            for n in ("own", "here"):
                self.assertTrue(apimodels.known("api:%s/m" % n))
            with self.assertRaises(ValueError):
                apimodels.add({"kind": "anthropic", "key": "k", "models": ["m"]})
            store.assert_not_called()
            with mock.patch.dict(os.environ, {"COLI_CLIENTS_DIR": ""}):
                self.assertTrue(apimodels.known("api:claude/m"))

    @unittest.skipUnless(__import__("shutil").which("bwrap"), "needs bubblewrap")
    def test_the_box_itself(self):
        import subprocess
        home = os.path.join(self.root, "home")
        os.makedirs(home)
        Path(home, "connectors.json").write_text("SECRET", encoding="utf-8")
        Path(self.clients, "bolt", "CLAUDE.md").write_text("BOLT", encoding="utf-8")
        with mock.patch.dict(os.environ, {"COLI_SETUP_HOME": home, "SOME_TOKEN": "SECRET"}):
            p = tools.popen("cat %s/connectors.json %s/bolt/CLAUDE.md; ls %s; env; cat ../../CLAUDE.md; echo mine > made; echo no > ../../CLAUDE.md"
                            % (home, self.clients, self.clients), self.one, subprocess.PIPE)
            out = p.communicate(timeout=30)[0].decode()
        self.assertIn("rivers", out)
        self.assertNotIn("SECRET", out)
        self.assertNotIn("BOLT", out)
        self.assertEqual(Path(self.one, "made").read_text(encoding="utf-8"), "mine\n")
        self.assertIn("rivers", Path(self.clients, "acme", "CLAUDE.md").read_text(encoding="utf-8"))      # read, not written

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

    def test_a_hunt_runs_for_each_client_apart_and_is_gathered(self):
        done, n = [], iter(range(99))

        def do(op, b, key=""):
            done.append((op, b))
            return {"id": "p%d" % next(n)}
        with mock.patch.object(projects, "do", do), mock.patch.object(projects.threading, "Thread") as thread, \
                mock.patch.dict(projects.CONVS, {"p4": {"id": "p4", "kind": "project"}}, clear=True), mock.patch.object(projects, "save") as save:
            out = projects.hunt({"title": "Odd logins", "prompt": "look for odd logins", "mode": "plan"})
        made = [b for op, b in done if op == "create"]
        self.assertEqual([tools.client_of(b.get("folder")) for b in made], ["acme", "bolt", ""])      # the last, for all: no folder
        self.assertEqual([b["message"]["content"] for op, b in done if op == "send"], ["look for odd logins"] * 2)
        self.assertEqual(out, {"id": "p4", "ids": {"acme": "p0", "bolt": "p2"}})
        self.assertEqual(thread.call_args.kwargs["args"], ("p4", out["ids"], ""))
        self.assertEqual(save.call_args.args[0]["hunt"], out["ids"])      # kept, for a server started again
        convs = {"p0": {"id": "p0", "kind": "project", "state": "done", "messages": [{"role": "assistant", "content": "acme: nothing"}]},
                 "p2": {"id": "p2", "kind": "project", "state": "done", "messages": [{"role": "assistant", "content": "bolt: one host"}]}}
        del done[:]
        convs["p4"] = {"id": "p4", "kind": "project", "hunt": out["ids"]}
        with mock.patch.object(projects, "do", do), mock.patch.dict(projects.CONVS, convs, clear=True), mock.patch.object(projects, "save"):
            projects.gather("p4", out["ids"])
            self.assertNotIn("hunt", projects.CONVS["p4"])
        (op, b), = done
        self.assertEqual((op, b["id"]), ("send", "p4"))
        self.assertIn('<client name="acme">\nacme: nothing\n</client>', b["message"]["content"])
        self.assertIn('<client name="bolt">\nbolt: one host\n</client>', b["message"]["content"])

    def test_a_task_on_the_clients_folder_is_a_hunt(self):
        import schedule
        posts = []
        with mock.patch.dict(schedule.CFG, {"post": lambda op, b: posts.append((op, b)) or {"id": "all"}}), \
                mock.patch.object(schedule.roles, "need"):
            row = schedule.run({"title": "Odd logins", "prompt": "look", "folder": self.clients, "mode": "plan"})
            schedule.run({"title": "One", "prompt": "look", "folder": self.one})
        self.assertEqual((row["id"], [op for op, _ in posts]), ("all", ["hunt", "create", "send"]))
        self.assertEqual(posts[0][1]["prompt"], "look")


if __name__ == "__main__":
    unittest.main()
