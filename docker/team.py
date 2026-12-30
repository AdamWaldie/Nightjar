#!/usr/bin/env python3
"""Nightjar for a team (docs/cloud.md): everyone signs in with Microsoft Entra ID and has a container of their own.

    python3 docker/team.py /srv/nightjar/team.ini
    docker compose -f /srv/nightjar/compose.json up -d --build --remove-orphans

team.ini is yours; compose.json, Caddyfile and keys.json are written beside it. Run both again after a change.

    [server]
    address = nightjar.example.com
    tenant = the Entra tenant's ID
    client = the app registration's (client) ID
    secret = its client secret
    # and, if wanted: model, context, parallel, gpu = yes, memory = 4g (each person's most), timezone,
    # certificate and key (files; without them Caddy gets one, which needs a public address), subnet

    [people]
    alex = the Object ID of that person in Entra

A person is known by the Object ID, which is never given to someone else; a name or an address can be.
Standard library only."""
import configparser
import hashlib
import ipaddress
import json
import os
import re
import secrets
import sys

CADDY = "docker.io/library/caddy:2.11.9"      # not before 2.11.2: forward_auth let a caller write the identity headers
SIGNIN = "quay.io/oauth2-proxy/oauth2-proxy:v7.15.6"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUID = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
OPTIONAL = {"model": "RedSage-Qwen3-8B", "context": "auto", "parallel": "4", "gpu": "no", "memory": "4g", "timezone": "UTC",
            "certificate": "", "key": "", "subnet": "10.213.0.0/16"}


def read(path):
    ini = configparser.ConfigParser(interpolation=None)
    with open(path, encoding="utf-8") as f:
        ini.read_file(f)
    s, people = dict(OPTIONAL, **ini["server"]), {n: i.lower() for n, i in ini["people"].items()}
    unknown = set(s) - set(OPTIONAL) - {"address", "tenant", "client", "secret"}
    if unknown:
        raise ValueError("[server]: not known: " + ", ".join(sorted(unknown)))
    for k in ("tenant", "client"):
        s[k] = s.get(k, "").lower()
        if not re.fullmatch(GUID, s[k]):
            raise ValueError(k + ": an ID such as 00000000-0000-0000-0000-000000000000")
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", s.get("address", "")):
        raise ValueError("address: a host name, without https://")
    if not s.get("secret"):
        raise ValueError("secret: the app registration's client secret")
    if bool(s["certificate"]) != bool(s["key"]):
        raise ValueError("certificate and key go together")
    if not people:
        raise ValueError("[people]: nobody")
    for n, i in people.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", n) or not re.fullmatch(GUID, i):
            raise ValueError("[people] %s: a name in letters, digits and hyphens, and the person's Object ID" % n)
    if len(set(people.values())) != len(people):
        raise ValueError("[people]: the same Object ID twice")
    return s, people


def service(name, oid):
    """the ID is in it: someone new with a leaver's name does not get the leaver's container and data"""
    return "p-%s-%s" % (name, oid.replace("-", ""))


def keys(path, people):
    """what only the containers know, made once: a new one would sign everybody out"""
    try:
        with open(path, encoding="utf-8") as f:
            k = json.load(f)
    except FileNotFoundError:
        k = {"cookie": secrets.token_hex(16), "engine": secrets.token_hex(32), "engine_page": secrets.token_hex(32), "people": {}}
    k["people"] = {i: k["people"].get(i) or secrets.token_hex(32) for i in people.values()}
    return k


def caddyfile(s, people):
    """who somebody is comes only from the sign-in: what a caller writes in these headers is removed first"""
    ids = ("X-Auth-Request-User", "X-Auth-Request-Email", "X-Auth-Request-Preferred-Username")
    drop = "".join("\t\trequest_header -%s\n" % h for h in ids + ("X-Nightjar-User", "X-Nightjar-Proxy-Key"))
    rows = "".join("""\t\t@%(at)s header X-Auth-Request-Email %(id)s
\t\thandle @%(at)s {
\t\t\treverse_proxy %(at)s:8790 {
\t\t\t\theader_up X-Nightjar-Proxy-Key {$KEY_%(env)s}
\t\t\t\theader_up X-Nightjar-User {http.request.header.X-Auth-Request-Preferred-Username}
\t\t\t\theader_up -Cookie
\t\t\t}
\t\t}
""" % {"at": service(n, i), "id": i, "env": i.replace("-", "_")} for n, i in people.items())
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
\troute /oauth2/* {
\t\treverse_proxy signin:4180
\t}
\troute {
%s\t\tforward_auth signin:4180 {
\t\t\turi /oauth2/auth
\t\t\tcopy_headers %s
\t\t\t@out status 401
\t\t\thandle_response @out {
\t\t\t\t@page header Sec-Fetch-Mode navigate
\t\t\t\tredir @page /oauth2/start?rd=/
\t\t\t\trespond `{"error":"sign in again"}` 401
\t\t\t}
\t\t}
\t\tlog_append user {http.request.header.X-Auth-Request-Preferred-Username}
\t\tlog_append user_id {http.request.header.X-Auth-Request-Email}
%s\t\trespond "You are signed in, but not in this server's list of people. Ask its administrator." 403
\t}
}
""" % (s["address"], "\ttls /certificate.pem /key.pem\n" if s["key"] else "", drop, " ".join(ids[1:]), rows)


def compose(s, people, k, folder):
    log = {"driver": "json-file", "options": {"max-size": "50m", "max-file": "20"}}
    shut = {"security_opt": ["no-new-privileges:true"], "cap_drop": ["ALL"], "restart": "unless-stopped", "logging": log}
    app = dict(shut, image="nightjar-app", init=True)
    who = {service(n, i): i for n, i in people.items()}
    engine = dict(app, build={"context": REPO, "dockerfile": "docker/Dockerfile.app"}, hostname="engine", shm_size="2gb",
                  volumes=["engine:/data"], networks=list(who), environment={
                      "COLI_UI_PASSWORD": k["engine_page"], "COLI_API_KEY": k["engine"], "COLIBRI_MODEL": s["model"],
                      "COLIBRI_PARALLEL": s["parallel"], "COLIBRI_CONTEXT": s["context"],
                      # several people's threads wait for the one engine
                      "COLI_MAX_QUEUE": "200", "COLI_QUEUE_TIMEOUT": "3600"})
    if s["gpu"].lower() in ("yes", "true", "1", "on"):
        engine["gpus"] = "all"
    signin = dict(shut, image=SIGNIN, networks=["front"], environment={
        "OAUTH2_PROXY_PROVIDER": "entra-id", "OAUTH2_PROXY_OIDC_ISSUER_URL": "https://login.microsoftonline.com/%s/v2.0" % s["tenant"],
        "OAUTH2_PROXY_CLIENT_ID": s["client"], "OAUTH2_PROXY_CLIENT_SECRET": s["secret"],
        "OAUTH2_PROXY_REDIRECT_URL": "https://%s/oauth2/callback" % s["address"],
        "OAUTH2_PROXY_OIDC_EMAIL_CLAIM": "oid", "OAUTH2_PROXY_EMAIL_DOMAINS": "*",      # who may in is Caddy's list
        "OAUTH2_PROXY_SCOPE": "openid profile offline_access", "OAUTH2_PROXY_CODE_CHALLENGE_METHOD": "S256",
        "OAUTH2_PROXY_COOKIE_SECRET": k["cookie"], "OAUTH2_PROXY_COOKIE_NAME": "__Host-nightjar", "OAUTH2_PROXY_COOKIE_SECURE": "true",
        "OAUTH2_PROXY_COOKIE_SAMESITE": "lax", "OAUTH2_PROXY_COOKIE_EXPIRE": "12h",
        "OAUTH2_PROXY_COOKIE_REFRESH": "30m",      # asks Entra again: a disabled account is out once its last token ends, in about an hour
        "OAUTH2_PROXY_SET_XAUTHREQUEST": "true", "OAUTH2_PROXY_REVERSE_PROXY": "true", "OAUTH2_PROXY_UPSTREAMS": "static://202",
        "OAUTH2_PROXY_HTTP_ADDRESS": "0.0.0.0:4180"})
    web = dict(shut, image=CADDY, cap_add=["NET_BIND_SERVICE"], ports=["80:80", "443:443"], networks=["front"] + list(who),
               volumes=[os.path.join(folder, "Caddyfile") + ":/etc/caddy/Caddyfile:ro", "certificates:/data"],
               environment={"KEY_" + i.replace("-", "_"): k["people"][i] for i in people.values()})
    web["labels"] = {"caddyfile": hashlib.sha256(caddyfile(s, people).encode()).hexdigest()}      # a changed file: a new container
    if s["key"]:
        web["volumes"] += [os.path.abspath(os.path.join(folder, s[a])) + ":/%s.pem:ro" % a for a in ("certificate", "key")]
    services = {"engine": engine, "signin": signin, "web": web}
    for name, i in who.items():      # on a network without the other people: none can reach another's
        services[name] = dict(app, networks=[name], volumes=[name + ":/data"], mem_limit=s["memory"], pids_limit=1000,
                              depends_on=["engine"], environment={
                                  "COLIBRI_ENGINE": "http://engine:8000", "COLI_API_KEY": k["engine"],
                                  "COLI_UI_PROXY_KEY": k["people"][i], "TZ": s["timezone"]})
    # small ones of our own: Docker's default pool ends after about 30 networks
    nets = ipaddress.ip_network(s["subnet"]).subnets(new_prefix=28)
    whole = {"name": "nightjar", "services": services, "volumes": {v: {} for v in ["engine", "certificates"] + list(who)},
             "networks": {n: {"ipam": {"config": [{"subnet": str(net)}]}} for n, net in zip(["front"] + list(who), nets)}}
    return json.dumps(whole, indent=1).replace("$", "$$")      # Compose reads a single $ as a variable


def write(path, text, mode):
    with open(os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".new", path)


def main(path):
    folder = os.path.dirname(os.path.abspath(path))
    s, people = read(path)
    if os.name == "posix" and os.stat(path).st_mode & 0o077:
        print("Other users of this server can read %s, which holds the client secret: chmod 600 it" % path, file=sys.stderr)
    k = keys(os.path.join(folder, "keys.json"), people)
    write(os.path.join(folder, "keys.json"), json.dumps(k, indent=1), 0o600)
    write(os.path.join(folder, "compose.json"), compose(s, people, k, folder), 0o600)
    write(os.path.join(folder, "Caddyfile"), caddyfile(s, people), 0o644)
    print("%d people. Now: docker compose -f %s up -d --build --remove-orphans" % (len(people), os.path.join(folder, "compose.json")))


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    try:
        main(sys.argv[1])
    except (OSError, ValueError, KeyError, configparser.Error) as e:
        sys.exit("team.py: %s" % e)
