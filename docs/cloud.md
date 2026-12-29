---
title: "On a server"
description: "colibri and its page in one container, with a password, for a team or a cloud machine."
---

# colibri on a server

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

## What to know before a team uses it

- **One password for everyone.** There are no user accounts: everyone sees every project. For accounts, put an
  identity-aware proxy in front.
- **Threads run commands as the container's user.** They can reach the files in `/data` and the network. Mount only
  the folders a project needs, and keep "ask first" on for anything that matters.
- **Connectors are shared too**: everyone with the password uses the accounts connected on the page.
- For private repositories and pushes, give the container's `git` a login. `gh` and `uvx` (CrowdStrike Falcon) are not in the image.
- The log holds the API key made at the first start.
- A change of model on the page lasts until the container restarts; `COLIBRI_MODEL` is the lasting one.
- Without Docker, on a machine several people log in to, set `COLI_UI_PASSWORD` as well: any local user can reach
  the page's port.

## A small laptop

No container is needed: run `setup.sh` or `START-HERE.bat`. With 8 GB of RAM choose `Qwen3.5-2B-CyberSec` (1.3 GB): on
a 4-core CPU without a GPU it writes about 13 to 16 tokens a second, and it makes mistakes a larger model does
not, so check what it says. With 16 GB, `RedSage-Qwen3-8B` (5 GB) is better and slower.
