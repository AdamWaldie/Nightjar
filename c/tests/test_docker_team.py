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
        for header in ("X-Auth-Id", "X-Auth-Roles", "X-Nightjar-Roles"):      # a caller's own are gone before the sign-in is asked
            self.assertLess(caddy.index("request_header -" + header), caddy.index("forward_auth"))
        door = json.loads(c["services"]["signin"]["environment"]["NIGHTJAR_DOOR"].replace("$$", "$"))
        self.assertEqual((door["oidc"]["secret"], door["oidc"]["id"], door["oidc"]["roles"]), ("a$b%c", "oid", "roles"))
        self.assertEqual(door["people"][ID % 3], {"at": a, "name": "alex"})
        self.assertNotIn("COLI_UI_ROLES", A["environment"])      # no [role ...]: nothing is held back, as before
        self.assertEqual(c["services"]["signin"]["networks"], ["front"])
        if os.name != "nt":
            for name in ("compose.json", "keys.json"):
                self.assertEqual(stat.S_IMODE((self.dir / name).stat().st_mode), 0o600)

    def test_a_change_keeps_the_others_and_a_name_used_again_starts_empty(self):
        before = self.made("alex = %s\nblair = %s\n" % (ID % 3, ID % 4))[0]["services"]
        after = self.made("alex = %s\nblair = %s\n" % (ID % 5, ID % 4))[0]["services"]
        same = [n for n in before if n.startswith("p-") and n in after]
        self.assertEqual([n[:7] for n in same], ["p-blair"])
        self.assertEqual(before[same[0]]["environment"], after[same[0]]["environment"])

    def test_roles_local_people_and_shared_folders(self):
        more = ("[local]\nsam = analyst, admin\n[role analyst]\ncan = commands, soc\neffort = high\ntokens = 8000\n"
                "[shared]\nhandbook = alex, sam:view\n")
        c, caddy = self.made("alex = %s\nblair = %s\n" % (ID % 3, ID % 4) + more)
        a, b, sam = (c["services"][x] for x in sorted(c["services"]) if x.startswith("p-"))
        self.assertEqual(json.loads(a["environment"]["COLI_UI_ROLES"]), {"analyst": {"can": ["commands", "soc"], "effort": "high", "tokens": 8000}})
        door = json.loads(c["services"]["signin"]["environment"]["NIGHTJAR_DOOR"].replace("$$", "$"))
        self.assertEqual(door["local"], {"sam": {"at": "p-sam-local", "roles": ["analyst", "admin"]}})
        self.assertIn("header_up X-Nightjar-Roles {http.request.header.X-Auth-Roles}", caddy)
        self.assertIn("s-handbook:/data/shared/handbook", a["volumes"])
        self.assertIn("s-handbook:/data/shared/handbook:ro", sam["volumes"])      # the one who only reads cannot write: the kernel says so
        self.assertFalse([v for v in b["volumes"] if "shared" in v])
        self.assertNotIn("shares", b["depends_on"])
        self.assertEqual(c["services"]["shares"]["cap_add"], ["CHOWN"])
        self.assertEqual(c["services"]["shares"]["network_mode"], "none")

    def test_a_space_is_a_container_of_its_people(self):
        more = "[local]\nsam = admin\n[role analyst]\ncan = commands\n[space soc]\npeople = alex, sam\nroles = analyst\n"
        c, caddy = self.made("alex = %s\nblair = %s\n" % (ID % 3, ID % 4) + more)
        a, b, sam = (x for x in sorted(c["services"]) if x.startswith("p-"))
        soc, A, B = c["services"]["t-soc"], c["services"][a], c["services"][b]
        self.assertEqual((soc["networks"], soc["volumes"], soc["environment"]["COLI_UI_SPACE"]), (["t-soc"], ["t-soc:/data"], "soc"))
        self.assertNotIn(soc["environment"]["COLI_UI_PROXY_KEY"], [A["environment"]["COLI_UI_PROXY_KEY"], B["environment"]["COLI_UI_PROXY_KEY"]])
        self.assertIn("reverse_proxy t-soc:8790", caddy)
        self.assertEqual((A["environment"].get("COLI_UI_SPACES"), B["environment"].get("COLI_UI_SPACES")), ("yes", None))
        door = json.loads(c["services"]["signin"]["environment"]["NIGHTJAR_DOOR"].replace("$$", "$"))
        self.assertEqual(door["spaces"], {"soc": {"at": "t-soc", "people": [a, sam], "roles": ["analyst"]}})
        self.assertNotIn("t-soc", [p["at"] for p in door["people"].values()])      # nobody signs in as the space

    def test_only_local_people_or_another_provider(self):
        c, _ = self.made("", "[server]\naddress = n.example.com\n[local]\nsam =\n")
        self.assertIsNone(json.loads(c["services"]["signin"]["environment"]["NIGHTJAR_DOOR"])["oidc"])
        other = "[server]\naddress = n.example.com\nissuer = https://id.example.com/\nclient = nightjar\nsecret = x\nroles = groups\n"
        c, _ = self.made("alex = 00u1abcd\n", other)
        door = json.loads(c["services"]["signin"]["environment"]["NIGHTJAR_DOOR"])
        self.assertEqual((door["oidc"]["issuer"], door["oidc"]["id"], door["oidc"]["roles"]), ("https://id.example.com/", "sub", "groups"))
        self.assertEqual(list(door["people"]), ["00u1abcd"])

    def test_what_is_refused(self):
        one = "alex = %s\n" % (ID % 3)
        for more in ("[role a]\ncan = everything\n", "[role a]\neffort = huge\n", "[role a]\ntokens = many\n", "[role a b]\ncan = soc\n",
                     "[shared]\nx = nobody\n", "[space x]\npeople = nobody\n", "[space x]\nroles = a\n", "[space x]\npeople = alex\nrole = a\n",
                     "[shared]\nx = alex:write\n", "[local]\nalex = a\n", "[local]\nsam = a b\n", "[other]\na = b\n"):
            with self.assertRaises(ValueError, msg=more):
                self.made(one + more)
        for server in (SERVER + "hours = 0\n", SERVER + "issuer = https://id.example.com\n", SERVER.replace("tenant", "issuer")):
            with self.assertRaises(ValueError, msg=server):
                self.made(one, server)
        one = "alex = %s\n" % (ID % 3)
        for people, server in ((one + "blair = %s\n" % (ID % 3), SERVER), ("alex = alex@example.com\n", SERVER),
                               ("a b { = %s\n" % (ID % 3), SERVER), ("", SERVER),
                               (one, SERVER.replace("nightjar.example.com", "x { }")), (one, SERVER + "modle = x\n")):
            with self.assertRaises(ValueError):
                self.made(people, server)


if __name__ == "__main__":
    unittest.main()
