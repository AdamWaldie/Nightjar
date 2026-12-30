---
title: "On a server"
description: "colibri and its page on a server: one container with a password, or a team with Microsoft Entra ID and a container each."
---

# colibri on a server

For more than one person, use [a team](#a-team): with the password alone, everyone who has it is the same user.

## One person

One container with the page, the projects and the engine. From a copy of this repository:

```sh
COLI_UI_PASSWORD='a long password' docker compose -f docker/compose.app.yml up -d --build
```

The first start downloads the model (`docker compose -f docker/compose.app.yml logs -f` shows it). The page is then on
port 8790 **of that machine only**. Reach it through an SSH tunnel:

```sh
ssh -L 8790:127.0.0.1:8790 you@the-server
```

or put a reverse proxy with HTTPS in front. Do not open the port to a network without HTTPS: the password and the
conversations would travel in clear.

| Variable | |
|---|---|
| `COLI_UI_PASSWORD` | the page's password, at least 12 characters. The container does not start without it |
| `COLIBRI_MODEL` | any name `colibri launch` takes; default `RedSage-Qwen3-8B`, a 5 GB security model |
| `COLIBRI_PARALLEL` | how many threads the engine answers at once (default 2) |
| `COLIBRI_CONTEXT` | `auto`, `32k`, `64k`, ... |
| `TZ` | the time zone of scheduled tasks, such as `Europe/London` (default `UTC`) |
| `COLIBRI_BIND` | the address the port opens on (default `127.0.0.1`) |

For an NVIDIA card, install the NVIDIA Container Toolkit and remove the `#` before `gpus: all`. Models, projects and
settings are in the `colibri-data` volume: back it up.

### What to know

- **One password, no accounts.** Whoever has it sees every project, uses every connector and runs commands. A proxy
  with a sign-in in front decides who gets in, but does not keep people apart.
- **Threads run commands as the container's user.** They can reach the files in `/data` and the network. Mount only
  the folders a project needs, and keep "ask first" on for anything that matters.
- For private repositories and pushes, give the container's `git` a login. `gh` and `uvx` (CrowdStrike Falcon) are not in the image.
- The log holds the API key made at the first start.
- A change of model on the page lasts until the container restarts; `COLIBRI_MODEL` is the lasting one.
- Without Docker, on a machine several people log in to, set `COLI_UI_PASSWORD` as well: any local user can reach
  the page's port.

## A team

Everyone signs in with Microsoft Entra ID and gets a container of their own: their projects, files, connectors, commands
and memory. The model and its engine are shared. Needed: Docker Compose, a host name for the server, ports 80 and 443.

1. In Entra, register an application (this organization only) with the **Web** redirect address
   `https://YOUR-ADDRESS/oauth2/callback`, and make a client secret. Conditional access and MFA are set there, on it.
2. Write `/srv/nightjar/team.ini`, readable by the administrator only (`chmod 600`):

   ```ini
   [server]
   address = nightjar.example.com
   tenant = the tenant ID
   client = the application (client) ID
   secret = the client secret
   model = RedSage-Qwen3-8B
   gpu = no
   # certificate = fullchain.pem     without these two Caddy gets a certificate, which needs a public address
   # key = privkey.pem

   [people]
   alex = the Object ID of that person (Entra, Users, the person's page)
   ```

3. From a copy of this repository:

   ```sh
   python3 docker/team.py /srv/nightjar/team.ini
   docker compose -f /srv/nightjar/compose.json up -d --build --remove-orphans
   ```

Run both again after a change of the list. Someone taken off it loses the container; the data stays in a volume
(`docker volume ls`) until you remove it. An account disabled in Entra is out in about an hour; taking it off the list
is at once. `team.ini`, `compose.json` and `keys.json` hold secrets: keep them out of a repository.

What to know:

- **Who did what**: `docker compose -f /srv/nightjar/compose.json logs web` has each request with its person, time and
  address. What was asked and which commands ran is in that person's projects, not in this log.
- **The engine is shared**: one model for all, changed in `team.ini`. When every place (`parallel`) is taken, requests wait.
- **The administrator of the server can read everything** in the volumes, connector keys included.
- **Containers reach the internet** and what the server reaches. If a client's network is reachable from it, limit that
  with a firewall. They share the server's kernel: apply its updates.
- **On a cloud machine, close the metadata address to the containers**: a command there could ask it for the machine's own
  identity. `iptables -I DOCKER-USER -d 169.254.169.254 -j DROP`, kept over restarts by your firewall's own means.
- **Chats of the Chat tab are kept in the browser**, not on the server. Projects and sessions are on the server.
- There is no sharing of a project between people: use a Git repository.

## A small laptop

No container is needed: run `setup.sh` or `START-HERE.bat`. With 8 GB of RAM choose `Qwen3.5-2B-CyberSec` (1.3 GB): on
a 4-core CPU without a GPU it writes about 13 to 16 tokens a second, and it makes mistakes a larger model does
not, so check what it says. With 16 GB, `RedSage-Qwen3-8B` (5 GB) is better and slower.
