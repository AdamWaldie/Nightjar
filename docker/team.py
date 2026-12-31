#!/usr/bin/env python3
"""Nightjar for a team (docs/cloud.md): everyone signs in, has a container of their own, and can do what their roles allow.

    python3 docker/team.py /srv/nightjar/team.ini
    docker compose -f /srv/nightjar/compose.json up -d --build --remove-orphans

team.ini is yours; compose.json, Caddyfile and keys.json are written beside it. Run both again after a change.

    [server]
    address = nightjar.example.com
    tenant = the Entra tenant's ID          (or issuer = https://... of another OpenID Connect provider)
    client = the app registration's (client) ID
    secret = its client secret
    # and, if wanted: model, context, parallel, gpu = yes, memory = 4g (each person's most), timezone, hours = 12 (a
    # sign-in lasts), roles = roles (the ID token's claim that names them), scope, certificate and key (files; without
    # them Caddy gets one, which needs a public address), subnet

    [people]
    alex = the Object ID of that person in Entra (with an issuer: the provider's `sub` of that person)

    [local]                                  people whose password is kept here: name = their roles
    sam = analyst, admin

    [role analyst]                           without any [role ...] everyone can do everything, as before
    can = commands, connectors, plugins, tasks, soc
    effort = high
    tokens = 8000
    threads = 8

    [shared]                                 a folder several people's projects can use: /data/shared/handbook
    handbook = alex, sam:view

    [space soc]                              a container several people enter: its projects, threads and files are theirs
    people = alex, sam                       together. What is done there is allowed by the space's roles, not the person's
    roles = analyst

A person is known by the provider's ID, which is never given to someone else; a name or an address can be. The role
`admin` opens /auth/team; `everyone` is a role all have. The sign-in is docker/door.py. Standard library only."""
import configparser
import hashlib
import ipaddress
import json
import os
import re
import secrets
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "ui"))
import roles as rules      # noqa: E402 - ui/roles.py: what a role is, read the same way where it is enforced

CADDY = "docker.io/library/caddy:2.11.9"      # not before 2.11.2: forward_auth let a caller write the identity headers
GUID = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
NAME = r"[a-z0-9][a-z0-9-]{0,30}"
OPTIONAL = {"model": "RedSage-Qwen3-8B", "context": "auto", "parallel": "4", "gpu": "no", "memory": "4g", "timezone": "UTC",
            "certificate": "", "key": "", "subnet": "10.213.0.0/16", "tenant": "", "issuer": "", "client": "", "secret": "",
            "roles": "roles", "scope": "openid profile email offline_access", "hours": "12"}
IDS = ("X-Auth-Id", "X-Auth-Name", "X-Auth-Roles")


def words(text):
    return [w.strip() for w in text.split(",") if w.strip()]


def service(name, oid):
    """the ID is in it: someone new with a leaver's name does not get the leaver's container and data"""
    return "p-%s-%s" % (name, oid.replace("-", "") if re.fullmatch(GUID, oid) else hashlib.sha256(oid.encode()).hexdigest()[:32])


def read(path):
    """team.ini as (the server's settings, the people: a container's name -> who it is for, the roles, the shared folders)"""
    ini = configparser.ConfigParser(interpolation=None)
    with open(path, encoding="utf-8") as f:
        ini.read_file(f)
    s = dict(OPTIONAL, **ini["server"])
    people, local = ({n: v.strip() for n, v in ini[k].items()} if ini.has_section(k) else {} for k in ("people", "local"))
    unknown = set(s) - set(OPTIONAL) - {"address"}
    if unknown:
        raise ValueError("[server]: not known: " + ", ".join(sorted(unknown)))
    other = [x for x in ini.sections() if x not in ("server", "people", "local", "shared") and not x.startswith(("role ", "space "))]
    if other:
        raise ValueError("not known: [%s]" % "], [".join(other))
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", s.get("address", "")):
        raise ValueError("address: a host name, without https://")
    if bool(s["certificate"]) != bool(s["key"]):
        raise ValueError("certificate and key go together")
    if not s["hours"].isdigit() or not 1 <= int(s["hours"]) <= 720:
        raise ValueError("hours: how long a sign-in lasts, 1 to 720")
    if people:
        s["tenant"], s["client"] = s["tenant"].lower(), s["client"].strip()
        if s["tenant"] and s["issuer"] or not (re.fullmatch(GUID, s["tenant"]) or re.fullmatch(r"https://[!-~]+", s["issuer"])):
            raise ValueError("tenant: the Entra tenant's ID such as 00000000-0000-0000-0000-000000000000, or issuer: https://...")
        if not re.fullmatch(r"[!-~]+", s["client"]) or s["tenant"] and not re.fullmatch(GUID, s["client"].lower()):
            raise ValueError("client: the application's (client) ID at the provider")
        if not s["secret"]:
            raise ValueError("secret: the app registration's client secret")
        if not re.fullmatch(r"[A-Za-z0-9_.:/-]+", s["roles"]) or not re.fullmatch(r"[!-~]+( [!-~]+)*", s["scope"]):
            raise ValueError("roles: the name of a claim; scope: words with a space between")
    elif not local:
        raise ValueError("[people] and [local]: nobody")
    who = {}
    for n, i in people.items():
        i = i.lower()
        if not re.fullmatch(NAME, n) or not re.fullmatch(GUID if s["tenant"] else r"[!-~]{1,200}", i):
            raise ValueError("[people] %s: a name in letters, digits and hyphens, and the person's ID at the provider" % n)
        who[service(n, i)] = {"name": n, "id": i, "key": i}
    if len({p["id"] for p in who.values()}) != len(people):
        raise ValueError("[people]: the same ID twice")
    for n, r in local.items():
        if not re.fullmatch(NAME, n) or n in people or any(not re.fullmatch(rules.NAME, x) for x in words(r)):
            raise ValueError("[local] %s: a name in letters, digits and hyphens that [people] does not have, and its roles" % n)
        who["p-%s-local" % n] = {"name": n, "local": words(r), "key": "local:" + n}
    policy = {}
    for x in ini.sections():
        if x.startswith("role "):
            r = dict(ini[x])
            for k in ("tokens", "threads"):
                if k in r:
                    r[k] = int(r[k]) if r[k].isdigit() else r[k]
            policy[x[5:].strip()] = dict(r, can=words(r.get("can", "")))
    rules.check(policy)
    shared, names = {}, {p["name"]: at for at, p in who.items()}
    for folder, members in (ini["shared"].items() if ini.has_section("shared") else ()):
        rows = {m.partition(":")[0].strip(): m.partition(":")[2].strip() for m in words(members)}
        if not re.fullmatch(NAME, folder) or not rows or set(rows) - set(names) or set(rows.values()) - {"", "view"}:
            raise ValueError("[shared] %s: people of this file with a comma between, `name:view` for one who only reads" % folder)
        shared[folder] = {names[n]: bool(how) for n, how in rows.items()}
    spaces = {}
    for x in ini.sections():
        if x.startswith("space "):
            n, sp = x[6:].strip(), dict(ini[x])
            members, held = words(sp.get("people", "")), words(sp.get("roles", ""))
            if (not re.fullmatch(NAME, n) or not members or set(members) - set(names) or set(sp) - {"people", "roles"}
                    or any(not re.fullmatch(rules.NAME, r) for r in held)):
                raise ValueError("[space %s]: a name in letters, digits and hyphens; people = of this file; roles = the space's" % n)
            spaces["t-" + n] = {"name": n, "key": "space:" + n, "people": sorted(names[m] for m in members), "roles": held}
    return s, who, policy, shared, spaces


def keys(path, who):
    """what only the containers know, made once: a new one would cut every page off"""
    try:
        with open(path, encoding="utf-8") as f:
            k = json.load(f)
    except FileNotFoundError:
        k = {"engine": secrets.token_hex(32), "engine_page": secrets.token_hex(32), "people": {}}
    k["people"] = {p["key"]: k["people"].get(p["key"]) or secrets.token_hex(32) for p in who.values()}
    return k


def caddyfile(s, who):
    """who somebody is comes only from the sign-in: what a caller writes in these headers is removed first"""
    drop = "".join("\t\trequest_header -%s\n" % h for h in IDS + ("X-Nightjar-User", "X-Nightjar-Roles", "X-Nightjar-Proxy-Key"))
    rows = "".join("""\t\t@%(at)s header X-Auth-Id %(at)s
\t\thandle @%(at)s {
\t\t\treverse_proxy %(at)s:8790 {
\t\t\t\theader_up X-Nightjar-Proxy-Key {$KEY_%(env)s}
\t\t\t\theader_up X-Nightjar-User {http.request.header.X-Auth-Name}
\t\t\t\theader_up X-Nightjar-Roles {http.request.header.X-Auth-Roles}
\t\t\t\theader_up -Cookie
\t\t\t}
\t\t}
""" % {"at": at, "env": at.replace("-", "_")} for at in who)
    return """# written by docker/team.py: change team.ini
%s {
%s\tlog {
\t\tformat filter {
\t\t\tfields {
\t\t\t\trequest>uri query {
\t\t\t\t\tdelete code
\t\t\t\t\tdelete state
\t\t\t\t}
\t\t\t\trequest>headers delete
\t\t\t}
\t\t}
\t}
\t@signin path /auth/* /oauth2/callback
\troute @signin {
\t\treverse_proxy signin:4180
\t}
\troute {
%s\t\tforward_auth signin:4180 {
\t\t\turi /auth/check
\t\t\tcopy_headers %s
\t\t\t@out status 401
\t\t\thandle_response @out {
\t\t\t\t@page header Sec-Fetch-Mode navigate
\t\t\t\tredir @page /auth/in
\t\t\t\trespond `{"error":"sign in again"}` 401
\t\t\t}
\t\t}
\t\tlog_append user {http.request.header.X-Auth-Name}
\t\tlog_append user_id {http.request.header.X-Auth-Id}
\t\tlog_append roles {http.request.header.X-Auth-Roles}
%s\t\trespond "You are signed in, but not in this server's list of people. Ask its administrator." 403
\t}
}
""" % (s["address"], "\ttls /certificate.pem /key.pem\n" if s["key"] else "", drop, " ".join(IDS), rows)


def door(s, who, spaces):
    """what docker/door.py is told: who may sign in, how, which container is theirs and which spaces they may enter"""
    oidc = {"issuer": s["issuer"] or "https://login.microsoftonline.com/%s/v2.0" % s["tenant"], "client": s["client"],
            "secret": s["secret"], "id": "oid" if s["tenant"] else "sub", "roles": s["roles"], "scope": s["scope"]}
    return {"address": s["address"], "hours": int(s["hours"]), "oidc": oidc if any("id" in p for p in who.values()) else None,
            "spaces": {t["name"]: {"at": at, "people": t["people"], "roles": t["roles"]} for at, t in spaces.items()},
            "people": {p["id"]: {"at": at, "name": p["name"]} for at, p in who.items() if "id" in p},
            "local": {p["name"]: {"at": at, "roles": p["local"]} for at, p in who.items() if "local" in p}}


def compose(s, people, policy, shared, k, folder, spaces):
    who = dict(people, **spaces)      # a space is one more container, kept apart like a person's
    member = {at for t in spaces.values() for at in t["people"]}
    log = {"driver": "json-file", "options": {"max-size": "50m", "max-file": "20"}}
    shut = {"security_opt": ["no-new-privileges:true"], "cap_drop": ["ALL"], "restart": "unless-stopped", "logging": log}
    app = dict(shut, image="nightjar-app", init=True)
    engine = dict(app, build={"context": REPO, "dockerfile": "docker/Dockerfile.app"}, hostname="engine", shm_size="2gb",
                  volumes=["engine:/data"], networks=list(who), environment={
                      "COLI_UI_PASSWORD": k["engine_page"], "COLI_API_KEY": k["engine"], "COLIBRI_MODEL": s["model"],
                      "COLIBRI_PARALLEL": s["parallel"], "COLIBRI_CONTEXT": s["context"],
                      # several people's threads wait for the one engine
                      "COLI_MAX_QUEUE": "200", "COLI_QUEUE_TIMEOUT": "3600"})
    if s["gpu"].lower() in ("yes", "true", "1", "on"):
        engine["gpus"] = "all"
    # the image has Python and nothing of the sign-in: its one file comes from this copy of the repository
    signin = dict(app, networks=["front"], entrypoint=["python3", "/door.py"], healthcheck={"disable": True},
                  volumes=[os.path.join(REPO, "docker", "door.py") + ":/door.py:ro", "signin:/data"],
                  environment={"NIGHTJAR_DOOR": json.dumps(door(s, people, spaces))})
    web = dict(shut, image=CADDY, cap_add=["NET_BIND_SERVICE"], ports=["80:80", "443:443"], networks=["front"] + list(who),
               volumes=[os.path.join(folder, "Caddyfile") + ":/etc/caddy/Caddyfile:ro", "certificates:/data"],
               environment={"KEY_" + at.replace("-", "_"): k["people"][p["key"]] for at, p in who.items()})
    web["labels"] = {"caddyfile": hashlib.sha256(caddyfile(s, who).encode()).hexdigest()}      # a changed file: a new container
    if s["key"]:
        web["volumes"] += [os.path.abspath(os.path.join(folder, s[a])) + ":/%s.pem:ro" % a for a in ("certificate", "key")]
    services = {"engine": engine, "signin": signin, "web": web}
    if shared:      # a new volume is root's: the image's user gets it, once, by the one container that may
        services["shares"] = dict(shut, image="nightjar-app", user="0", cap_add=["CHOWN"], restart="no", network_mode="none",
                                  entrypoint=["chown", "1000:1000"] + ["/s/" + n for n in shared], healthcheck={"disable": True},
                                  volumes=["s-%s:/s/%s" % (n, n) for n in shared])
    for at, p in who.items():      # on a network without the other people: none can reach another's
        mine = ["s-%s:/data/shared/%s%s" % (n, n, ":ro" if members[at] else "") for n, members in shared.items() if at in members]
        services[at] = dict(app, networks=[at], volumes=[at + ":/data"] + mine, mem_limit=s["memory"], pids_limit=1000,
                            depends_on=dict({"engine": {"condition": "service_started"}},
                                            **({"shares": {"condition": "service_completed_successfully"}} if mine else {})),
                            environment=dict({"COLIBRI_ENGINE": "http://engine:8000", "COLI_API_KEY": k["engine"],
                                              "COLI_UI_PROXY_KEY": k["people"][p["key"]], "TZ": s["timezone"]},
                                             **({"COLI_UI_ROLES": json.dumps(policy)} if policy else {}),
                                             **({"COLI_UI_SPACE": p["name"]} if at in spaces else {}),
                                             **({"COLI_UI_SPACES": "yes"} if at in member else {})))
    # small ones of our own: Docker's default pool ends after about 30 networks
    nets = ipaddress.ip_network(s["subnet"]).subnets(new_prefix=28)
    whole = {"name": "nightjar", "services": services,
             "volumes": {v: {} for v in ["engine", "certificates", "signin"] + list(who) + ["s-" + n for n in shared]},
             "networks": {n: {"ipam": {"config": [{"subnet": str(net)}]}} for n, net in zip(["front"] + list(who), nets)}}
    return json.dumps(whole, indent=1).replace("$", "$$")      # Compose reads a single $ as a variable


def write(path, text, mode):
    with open(os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".new", path)


def main(path):
    folder = os.path.dirname(os.path.abspath(path))
    s, who, policy, shared, spaces = read(path)
    if os.name == "posix" and os.stat(path).st_mode & 0o077:
        print("Other users of this server can read %s, which holds the client secret: chmod 600 it" % path, file=sys.stderr)
    k = keys(os.path.join(folder, "keys.json"), dict(who, **spaces))
    write(os.path.join(folder, "keys.json"), json.dumps(k, indent=1), 0o600)
    write(os.path.join(folder, "compose.json"), compose(s, who, policy, shared, k, folder, spaces), 0o600)
    write(os.path.join(folder, "Caddyfile"), caddyfile(s, dict(who, **spaces)), 0o644)
    print("%d people. Now: docker compose -f %s up -d --build --remove-orphans" % (len(who), os.path.join(folder, "compose.json")))


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    try:
        main(sys.argv[1])
    except (OSError, ValueError, KeyError, configparser.Error) as e:
        sys.exit("team.py: %s" % e)
