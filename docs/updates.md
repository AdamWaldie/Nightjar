---
title: "Updates in this build"
description: "This fork takes upstream's engines and code only after a review: how to check a release and approve it."
---

# Updates, reviewed first

This repository is its own build of colibri. Upstream ([JustVugg/colibri](https://github.com/JustVugg/colibri)) keeps
improving the engines and the app; nothing of theirs reaches a computer that runs this build until someone here has
looked at it and approved it.

- **The engines** come from the one upstream release named in `APPROVED_RELEASE`, in `c/setup_components.py`. The
  installers, `colibri launch`, `colibri update` and the page never look at a newer one. Every package is still
  checked against that release's signed index.
- **The app** (the commands, the page, the skills) is this repository's own. The installers put it over the
  release's; `colibri update` never brings upstream's.

A weekly workflow (`.github/workflows/upstream.yml`) opens an issue when upstream publishes a release newer than the
approved one. It changes nothing.

## Take an upstream release

On a branch, with `X.Y.Z` the new release:

```sh
git remote add upstream https://github.com/JustVugg/colibri   # the first time
git fetch upstream tag vX.Y.Z
git diff vOLD vX.Y.Z --stat                                    # what changed upstream since the approved one
git merge vX.Y.Z
```

1. **Read the changes.** First what runs with your rights or faces the network: `install.sh`, `install.ps1`,
   `c/setup_*.py`, `c/openai_server.py`, `ui/`, `.github/workflows/`, and any new download address or key
   (`TRUSTED_KEYS`). The engines are C: read `git diff` for the ones you use.
2. **Set `APPROVED_RELEASE = "X.Y.Z"`** in `c/setup_components.py`. This is the approval.
3. **Test**: `make -C c check`, then install from the branch on one computer and run a project.
4. **Merge** the pull request, with a second person's review.

A signature shows a package is the one upstream published. It does not show it is safe, and this build has had no
outside security audit.

## Update the computers

| | |
|---|---|
| A git clone, Linux or macOS | `git pull && ./setup.sh`, then `colibri update` for the engine |
| A git clone, Windows | double-click `UPDATE.bat` |
| A downloaded ZIP | unzip the new one over the old, then `./setup.sh` or `UPDATE.bat` |
| Docker | `git pull`, then the `docker compose ... up -d --build` of [cloud.md](cloud.md) |

`colibri update --rollback` goes back to the engine before. Models, projects, the pack and the settings are kept.

## Your own branding and skills

They live in a **pack**, a zip beside the code rather than in it, so an update never touches them and a private one
never has to be committed. Put it beside `setup.sh` as `pack.zip` before you install (git ignores that name), or
import it on the page: Settings, Name and pack. What is in a pack: the first lines of `ui/pack.py`.
