"""docker/team.py: what it writes keeps people apart, and refuses what would not"""
import importlib.util
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("team", Path(__file__).resolve().parents[2] / "docker" / "team.py")
team = importlib.util.module_from_spec(spec)
spec.loader.exec_module(team)

ID = "%08d-0000-4000-8000-000000000000"
SERVER = "[server]\naddress = nightjar.example.com\ntenant = %s\nclient = %s\nsecret = a$b%%c\n" % (ID % 1, ID % 2)


class TeamTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def made(self, people, server=SERVER):
        (self.dir / "team.ini").write_text(server + "[people]\n" + people)
        team.main(str(self.dir / "team.ini"))
        return json.loads((self.dir / "compose.json").read_text()), (self.dir / "Caddyfile").read_text()

    def test_each_person_is_alone(self):
        c, caddy = self.made("alex = %s\nblair = %s\n" % (ID % 3, ID % 4))
        a, b = (x for x in c["services"] if x.startswith("p-"))
        A, B = c["services"][a], c["services"][b]
        self.assertFalse(set(A["networks"]) & set(B["networks"]))
        self.assertFalse(set(A["volumes"]) & set(B["volumes"]))
        self.assertNotEqual(A["environment"]["COLI_UI_PROXY_KEY"], B["environment"]["COLI_UI_PROXY_KEY"])
        self.assertNotIn("ports", A)
        self.assertNotIn("front", A["networks"])      # the sign-in is out of their reach too
        self.assertNotIn(A["environment"]["COLI_UI_PROXY_KEY"], caddy)
        self.assertLess(caddy.index("request_header -X-Auth-Request-Email"), caddy.index("forward_auth"))
        self.assertEqual(c["services"]["signin"]["environment"]["OAUTH2_PROXY_CLIENT_SECRET"], "a$$b%c")
        if os.name != "nt":
            for name in ("compose.json", "keys.json"):
                self.assertEqual(stat.S_IMODE((self.dir / name).stat().st_mode), 0o600)

    def test_a_change_keeps_the_others_and_a_name_used_again_starts_empty(self):
        before = self.made("alex = %s\nblair = %s\n" % (ID % 3, ID % 4))[0]["services"]
        after = self.made("alex = %s\nblair = %s\n" % (ID % 5, ID % 4))[0]["services"]
        same = [n for n in before if n.startswith("p-") and n in after]
        self.assertEqual([n[:7] for n in same], ["p-blair"])
        self.assertEqual(before[same[0]]["environment"], after[same[0]]["environment"])

    def test_what_is_refused(self):
        one = "alex = %s\n" % (ID % 3)
        for people, server in ((one + "blair = %s\n" % (ID % 3), SERVER), ("alex = alex@example.com\n", SERVER),
                               ("a b { = %s\n" % (ID % 3), SERVER), ("", SERVER),
                               (one, SERVER.replace("nightjar.example.com", "x { }")), (one, SERVER + "modle = x\n")):
            with self.assertRaises(ValueError):
                self.made(people, server)


if __name__ == "__main__":
    unittest.main()
