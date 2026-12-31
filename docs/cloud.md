---
title: "On a server"
description: "colibri and its page on a server: one container with a password, or a team with sign-in, roles and a container each."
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

Everyone signs in and gets a container of their own: their projects, files, connectors, commands and memory. The model
and its engine are shared; projects are shared in [a space](#a-space-for-several-people). What each person may do there comes from their roles. Needed: Docker Compose, a host name
for the server, ports 80 and 443.

1. In Entra, register an application (this organization only) with the **Web** redirect address
   `https://YOUR-ADDRESS/oauth2/callback`, and make a client secret. Conditional access and MFA are set there, on it.
   For roles, add **App roles** to the registration (their *Value* is the role's name here, such as `analyst` and
   `admin`) and assign them to people or groups under Enterprise applications.
2. Write `/srv/nightjar/team.ini`, readable by the administrator only (`chmod 600`):

   ```ini
   [server]
   address = nightjar.example.com
   tenant = the tenant ID
   client = the application (client) ID
   secret = the client secret
   model = RedSage-Qwen3-8B
   gpu = no
   # hours = 12                      how long a sign-in lasts
   # certificate = fullchain.pem     without these two Caddy gets a certificate, which needs a public address
   # key = privkey.pem

   [people]
   alex = the Object ID of that person (Entra, Users, the person's page)

   [role analyst]
   can = commands, connectors, plugins, tasks, soc
   effort = high
   tokens = 8000
   threads = 8

   [role everyone]
   tokens = 2000
   ```

3. From a copy of this repository:

   ```sh
   python3 docker/team.py /srv/nightjar/team.ini
   docker compose -f /srv/nightjar/compose.json up -d --build --remove-orphans
   ```

Run both again after a change of the file. Someone taken off it loses the container; the data stays in a volume
(`docker volume ls`) until you remove it. An account disabled at the provider is out within half an hour; taking it
off the list is at once. `team.ini`, `compose.json` and `keys.json` hold secrets: keep them out of a repository.

### Roles

Without any `[role ...]` everyone on the list can do everything. With one, a person can do what their roles say and
nothing else of this list; chatting, projects and editing a project's files are everybody's.

| `can` | |
|---|---|
| `commands` | commands of the model and typed ones, background commands, Git, connectors that are a program, coding agents |
| `connectors` | adding, signing in to and using connectors |
| `plugins` | installing plugins and marketplaces |
| `tasks` | scheduled tasks |
| `soc` | the security tools |

`effort` (`off`, `low`, `medium`, `high`, `max`), `tokens` (the longest answer) and `threads` (of a project at work at
once) are limits. A person with several roles has all their powers, and of each limit the largest that one of those
roles sets. `everyone` is a role all have. A change at the provider reaches a signed-in person within half an hour; a
change of `team.ini` when the two commands are run again.

The role `admin` opens `https://YOUR-ADDRESS/auth/team`: who is on the list, their roles, last sign-in and sessions,
a button that ends a person's sessions, and the last sign-ins, wrong passwords and refusals. Ending the sessions of
someone who signs in at the provider makes them sign in again; to keep them out, disable them there or take them off
the list.

### Another provider, or passwords

Any OpenID Connect provider works in Entra's place: instead of `tenant`, write `issuer = https://...` as the provider
names itself, and in `[people]` each person's `sub` there. `roles = groups` reads the roles from another claim of the
ID token; `scope = openid profile email` changes what is asked for (Google refuses `offline_access`).

People without an account at the provider get a password kept on this server:

```ini
[local]
sam = analyst, admin
```

```sh
docker compose -f /srv/nightjar/compose.json exec signin python3 /door.py password sam
```

prints a password that works once within a day, to choose their own (12 characters or more). An administrator makes
a new one the same way, or on `/auth/team`. Five wrong passwords lock a name for 15 minutes. There is no second
factor for these passwords, and they are not checked against lists of leaked ones: prefer the provider where there
is one. `[people]` may be left out when everyone is in `[local]`. A name of `[local]` used again for somebody new
gets the old container: remove its volume first.

### A folder for several people

```ini
[shared]
handbook = alex, sam:view
```

Each of them finds `/data/shared/handbook` and can make a project on it; `:view` only reads, which the system
enforces. The sessions on it stay each person's own.

### A space for several people

```ini
[space soc]
people = alex, sam
roles = analyst
```

A space is one more container, which its people enter instead of their own: **Spaces** in the page's menu, or
`https://YOUR-ADDRESS/auth/space`. What is there is everybody's of the space, live: the projects and sessions, their
threads and messages (each with the name of who wrote it), the files, notes, connectors, skills and scheduled tasks.
Anyone of the space can answer a thread's question, stop it or delete the project. **Your own** on the same page
goes back.

- What can be done in a space is what the space's `roles` allow, the same for all its people, whatever their own
  roles are: a thread started by one goes on while another is there. Without `roles` it is the role `everyone`.
- A connector signed in to there is used by all the space's people, with that one account.
- A project is made in a space or in a person's own container, and stays there. To bring one over, put its folder in
  a Git repository and start a session on it in the space.
- A person taken out of `people` is out at the next request. A space taken off the file loses its container; its
  volume (`nightjar_t-soc`) stays until you remove it.
- The space is the browser's, not the tab's: a tab left open in another one says so and reloads.
- Chats of the Chat tab are not in it: they are in each person's browser.
- `/auth/team`'s log has who entered which space; `logs web` has each request with the person and, as `user_id`,
  the container (`t-soc`).

What to know:

- **Who did what**: `/auth/team` and `docker compose -f /srv/nightjar/compose.json logs signin` have the sign-ins;
  `logs web` has each request with its person, roles, time and address, a role's refusal as a 403. What was asked and
  which commands ran is in that person's projects, not in these logs.
- **A role is held by the person's own container.** Someone whose role has `commands` runs programs in it, and with
  them can step over the limits of effort and answer length. The powers themselves, and one person's data against
  another's, do not depend on that.
- **The engine is shared**: one model for all, changed in `team.ini`. When every place (`parallel`) is taken, requests
  wait. A role cannot choose another model, and `memory` is each person's, not a role's.
- **The administrator of the server can read everything** in the volumes, connector keys and the provider's refresh
  tokens included.
- **Containers reach the internet** and what the server reaches. If a client's network is reachable from it, limit that
  with a firewall. They share the server's kernel: apply its updates.
- **On a cloud machine, close the metadata address to the containers**: a command there could ask it for the machine's own
  identity. `iptables -I DOCKER-USER -d 169.254.169.254 -j DROP`, kept over restarts by your firewall's own means.
- **Chats of the Chat tab are kept in the browser**, not on the server. Projects and sessions are on the server.
- **Coming from the version with oauth2-proxy**: run the two commands again. Everyone signs in once more; the redirect
  address at Entra stays as it is.

## A small laptop

No container is needed: run `setup.sh` or `START-HERE.bat`. With 8 GB of RAM choose `Qwen3.5-2B-CyberSec` (1.3 GB): on
a 4-core CPU without a GPU it writes about 13 to 16 tokens a second, and it makes mistakes a larger model does
not, so check what it says. With 16 GB, `RedSage-Qwen3-8B` (5 GB) is better and slower.
