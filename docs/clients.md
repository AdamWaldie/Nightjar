# One Nightjar for several clients

Set `COLI_CLIENTS_DIR` to a folder that holds one folder for each client, and start the UI. Without it nothing changes.

```
clients/
  acme/
    CLAUDE.md            what your analysts know of this client: written by them, read by every project of the client
    .claude/skills/      this client's skills
    incidents/
      2026-12-31-phish/  a project's folder: one incident
```

A project belongs to the client whose folder its own folder is in.

| | With `COLI_CLIENTS_DIR` |
| --- | --- |
| A project's folder | must be inside a client's folder |
| Connectors | each is given to one client (Connectors, the list beside its name); a thread gets only its client's. A project without a folder, a chat of the page and a connector given to nobody get none |
| `CLAUDE.md` | the client's, then the project folder's |
| Skills | everyone's, then the client's `.claude/skills`. `save_skill` writes in the client's folder, and refuses the name of one everyone has |
| Notes (`remember`) | belong to the project and are deleted with it. What should last goes in the client's `CLAUDE.md`, by hand |
| Models | the engine here, or a service at this computer or a private address written in numbers (`http://10.0.0.5:8000/v1`). A provider's API, Claude's too, is refused, also in the Chat tab: a client's data does not leave your network |
| Commands | run in [bubblewrap](https://github.com/containers/bubblewrap): they write in the project's folder, read the client's folder, and do not see this user's home, colibri's home or the other clients. Without `bwrap` (Windows, macOS) they are refused |

## A hunt for every client

In Scheduled, make a task whose folder is the clients' folder itself (`COLI_CLIENTS_DIR`), on a schedule or run by hand.
It starts the same work once for each client, in a project of its own at `<client>/hunts/<name>-<time>`, so each
sees only its client's connectors, `CLAUDE.md` and skills. When they have all ended (one that waits for your yes is not
ended), their answers are sent to one more project, "<name> · all clients", which has no folder and so no connectors: the
only place where the clients' findings are together. A server started again in the middle gathers what was answered.

## What it does not separate

- A connector that is a command (CrowdStrike Falcon) is started outside the box, with the server's environment.
- A project made from a repository address is cloned outside the clients' folder: it has no client, so no connectors and no commands.
- Programs installed in this user's home (`~/.local/bin`) are not in the box.
- The engine is one for all. Keep what it writes about prompts off: `KVSAVE=0`, `V4_PREFIX_CKPT_DISK=0`,
  `USAGE_SAVE=0`, and leave `COLI_DEBUG`, `COLI_TOOL_TRACE`, `ROUTE_TRACE`, `Q38_PREFIX_DISK` and `COLI_K3_CKPT_DIR` unset.
- Web search goes to DuckDuckGo unless `--searx` names your own SearXNG.
- Conversations of the Chat tab are kept by the browser, for all clients together.
