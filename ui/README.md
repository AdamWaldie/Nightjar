# colibri's chat UI

One page (`index.html`, no build step) and a small server (`server.py`, Python's standard
library only) in front of a colibri gateway.

```
coli web --model ~/colibri-models/qwen36-35b       # the gateway on 127.0.0.1:8000 and the UI on :8790, the browser opened on it
```

`coli web` (and `coli start`, after `coli setup`) starts the UI beside the gateway, on the
gateway's port + 790 (`--ui-port` picks another), and stops it with the gateway. `coli ui`
starts the UI alone, next to a gateway that already runs (`coli serve`), here or elsewhere
with `--backend http://HOST:PORT`. The server proxies
`/v1/`, `/health`, `/profile` and `/experts` to the gateway, so the page and the API share
one origin (the gateway sends no CORS headers); a chat stream passes through chunk by chunk,
and when the page stops a request the upstream connection closes, which stops the engine.

While the UI listens on this machine only (the default), those paths answer only a request whose
`Host` names this machine (`127.0.0.1`, `localhost`, `[::1]`), as the gateway itself does, so a web
page on another site cannot reach the gateway through a name it re-points here. If the UI is
reached through a reverse proxy or a tunnel name, add that name with `--allowed-host NAME`
(repeatable, or `COLI_ALLOWED_HOSTS=a,b`). A UI bound to `0.0.0.0` or a LAN address is unchanged.

The page-only routes (`/agents`, `/models/`, `/web/`, `/doc/extract`, which download and switch
models, open agents and fetch pages) answer only a caller on this machine: their `Host`, `Origin` and
`X-Colibri-UI` checks are headers the caller writes, so they also check the caller's address. On a UI
bound to `0.0.0.0` or a LAN address a request from another machine gets 403. Docker's port mapping and a
reverse proxy show a peer that is not loopback; there, and only if you want the Models page and the rest
reachable that way, start the UI with `--allow-remote-ui` (or `COLI_UI_ALLOW_REMOTE=1`, which `coli serve`
passes on). That gives anyone who can reach the port those routes, with no key.

A reverse proxy on the same machine shows a loopback peer, so a request carrying `X-Forwarded-For`,
`Forwarded`, `X-Real-IP`, `X-Forwarded-Host` or `X-Forwarded-Proto` counts as remote: no session cookie
(so no `COLI_API_KEY` from it) and no page-only routes. Have the proxy forward the public `Host`;
`--proxied-as-local` (or `COLI_UI_PROXIED_AS_LOCAL=1`) treats such requests as local, only if everyone
who can reach the proxy may use the key.

## What it does

- **Chat**: streaming, the reasoning in its own block (open or closed while it streams, the
  choice kept), Markdown, copy, regenerate and continue, conversations kept in the browser.
  A turn stopped while it was still reasoning continues inside its open block (Qwen3.6 and
  Qwen3.8). HTML code blocks open as a page in the right panel. LaTeX math (`$...$`, `$$...$$`,
  `\(...\)`, `\[...\]`) is drawn as MathML by the browser itself, no library needed.
- **Chat and Code**: two tabs at the top of the list. Chat holds the conversations; Code the projects and the
  sessions, and "New session" starts one with its first message (a working folder is optional).
- **Projects**: "New project" opens a conversation with a coordinator, which splits the work and
  starts worker threads (tools `start_thread`, `message_thread`, `read_thread`, `stop_thread`,
  `list_threads`, `resolve_thread`). Each thread has its own context and gets the project's instructions.
  A result is posted in the coordinator's conversation as soon as it is there, and the coordinator
  checks it, asks for more or answers (at most 24 times before the next message of yours; with one
  engine slot, or threads on another model, once they are all through). The panel on the right lists
  the threads (waiting on you, working, idle, resolved), what they changed, and the project's context.
  A thread can be opened beside its coordinator, written to, stopped and resolved; "+" starts one of
  your own. A project can be paused. A message sent to a thread at work is heard at its next step.
- **Working with a thread**: permissions for the project or one thread (Plan: it only reads, and shows a
  plan to approve; Ask; Edits allowed; Never ask), questions with answers to pick, a list of its steps,
  `@` for a file of the folder, files attached to a message,
  an earlier message edited and sent again: the page asks whether the files edited since go back too. What a command
  changed does not go back. A message that begins with `!` is a command of yours, run in the folder at once: the model
  reads its output with the next message. A click on a line in the changes panel starts a comment on it. `CLAUDE.md` or `AGENTS.md` and the skills of the folder (`.claude/skills`, `.agents/skills`)
  are read by its threads.
- **Model and effort**, for each chat, project and thread: the star in the model menu sets the default. The
  engine holds one model, so it is changed between answers. Effort (off to max) is sent as
  `reasoning_effort` and as a `thinking_budget`; a family that refuses one is asked again without it.
- **Skills** (`skillbook.py`): a window to read, search, edit, write and remove Agent Skills. Yours are changed where
  they are, with the text before (`.bak`) and the first one (`.orig`) beside them; one of a plugin, or a built-in one, is
  copied to yours first. **Create with the model** and **Improve with the model** open a project that writes, tries and
  saves the skill with you (`c/skills.d/skill-creator`, tool `save_skill`, saved in `~/.agents/skills` after your yes).
  The skills and agents in Claude Code's and Codex's own folders are used only if you turn them on in Settings, and
  after Nightjar's: many need tools that only those apps have.
- **Translate a skill**, to English unless you choose another language, with the model on this computer. The program keeps
  headings, lists, tables, links and code as they are and gives the model only the sentences, and the comments and text
  blocks that are not in English. Each sentence is compared with its original (code, addresses, numbers, bold, length), a
  wrong one is asked again, and a second pass looks for a lost condition or warning. What is still in doubt is listed by
  line. Nothing is saved before you say so. A small model makes more mistakes: read the lines it lists.
- **Commands in the background** (`jobs.py`): a thread can leave a development server or a watcher running, after the
  same yes. The Threads panel shows it with its output, a Stop button and, when the browser is on the same machine, a
  preview of its address. It ends with its project (deleted or archived) or with the server.
- **Memory**: the coordinator notes facts for later sessions on the same folder (`<colibri's home>/notes.json`, 4,000
  characters). They are shown under Context and edited in the project's settings.
- **How projects run**:
  As many threads run at once as the server has KV slots (`--kv-slots`); the others wait. They run in
  the server (`projects.py`), so they go on with the page closed, and are kept in `<colibri's home>/projects`;
  a restart of the server stops the turns at work. A project can have a folder: its threads then
  list, read, search, write and edit files in it and run commands (`tools.py`), each asked for first,
  edits allowed, or everything allowed. Commands run with the rights of the user who started the
  server: they are **not** in a sandbox. `.git`, `.github`, `.claude` and editor folders are always asked for.
  "Security tools" adds `extract_iocs`, `decode_text`, `parse_email`, `cve_lookup` (NVD, EPSS, CISA KEV)
  and `file_facts` (`soctools.py`). The coordinator and the threads can use different models; the engine
  holds one at a time, so it is restarted between them. It needs a model that calls tools well.
- **A password**: `COLI_UI_PASSWORD` (12 characters or more) puts a login before everything. Projects answer
  only this machine or a login, whatever `--allow-remote-ui` says. It is one login for all: a team signs in with
  its identity provider or a password each, has a container each, and does what its roles allow (`docker/team.py`,
  `docker/door.py`, `ui/roles.py`, `docs/cloud.md`).
- **Several clients**: `COLI_CLIENTS_DIR` names a folder with one folder for each client. A project in a client's folder gets
  only that client's connectors, `CLAUDE.md` and skills, keeps its notes to itself and runs its commands in a box
  ([docs/clients.md](../docs/clients.md)).
- **Plugins** (`plugins.py`): sets of Agent Skills, installed with one click. The four of the list (SOC and hunting;
  Microsoft 365, Entra and Azure; incident response and forensics; code review) come from one commit of two public
  repositories, and are refused if the files are not the ones whose hash is in `plugins.py`. A public GitHub link or
  a zip can be imported too: nobody has checked those. They are kept in `~/.agents/plugins`. A plugin's agents can be
  given a thread; its connectors arrive turned off; its hooks (commands that start by themselves) are not run.
  A repository that holds several plugins gives only its skills.
- **Connectors** (`connectors.py`): the tools of another program or service over MCP, in threads and in chats. Eight
  are listed (Microsoft Learn, GitHub, Atlassian, Microsoft Sentinel, CrowdStrike Falcon,
  DeepWiki, Context7, Hugging Face); others by address, command or a `mcpServers` JSON. Each use is asked for unless
  you said always; Plan gets only the tools marked read-only. What the model sends goes to that service, and a connector
  that is a command runs with your rights. Keys are kept in `<colibri's home>/connectors.json`, readable by its owner
  only, and are not sent to the page.
- **Scheduled** (`schedule.py`): a task that starts a session by itself, once, hourly, daily, on weekdays or weekly, in
  the server's local time and only while the server is on. A run missed by less than a week is done once. A gateway key
  typed in the page is not known to the server, so these runs need the server's own.
  The coordinator can propose one; it is saved after your yes.
- **Git** (`gitwork.py`): give a session `owner/repo`, a GitHub link or any clone address (`#branch` for one) and it is
  cloned, with a branch and a folder of its own; "Separate copy" does the same for a folder that is a repository. The
  changes panel shows the branch and commits, pushes, opens a pull request and shows its checks. The login is the one
  `git` has here; without the `gh` program the pull request opens in the browser and checks are not shown.
- **Diagrams**: "Draw the diagram" on a `mermaid` block. The library (2.7 MB, checked against its hash) is downloaded
  the first time.
- **Get a model** (in every model menu): security, abliterated (the refusals removed) and general models, or a
  search of Hugging Face, each installed and then used in that chat. No model's answers have been evaluated here.
- **API models and remote compute** (`apimodels.py`): a provider's API, or your own server on a remote GPU machine or
  cluster (vLLM, llama.cpp, colibri), by its address: anything that answers the OpenAI chat API. Add one under "Get a
  model", tab "API / remote" (also offered on the first screen, so no local model is needed); its models then appear in
  every model menu and in a project's settings, for chats, coordinators and threads. Chats and projects stay on this
  computer, and each request sends the conversation to that service. Keys are kept in `<colibri's home>/providers.json`,
  readable by its owner only, and are not sent to the page; only this machine or a login can use them. The address is
  https, or http for this computer or a private network address written in numbers. An API model needs no engine slot,
  so it runs beside the local model without a switch. **Claude** ("Claude (Anthropic)" in the same form) is asked through
  Anthropic's own Messages API: the request and the streamed answer are translated in the server, with tools, pictures
  in a message, the reasoning's summary, the effort, and the cache of what was read before. A request Claude declines
  is run again on another model by Anthropic where the model allows it (`fallbacks`), else shown as an error. Claude's
  reasoning is not sent back between turns. Not yet: an API model as the default of all, and pictures sent to one from
  the Chat tab.
- **Dictation and reading aloud**: the microphone writes with Whisper on this machine; an answer is read
  only by a voice installed on the computer, never by an online one.
- **Files out**: an answer or a conversation is saved as Word, Markdown, JSON or, by printing, PDF. A thread that
  writes a `.docx`, `.pptx` or `.xlsx` gets a real file (`office.py`: text, lists and tables, no pictures, templates
  or formulas).
- **Speech, pictures and translation** (`speech.py`, Settings): Whisper large-v3 turns an attached recording into text and
  NLLB-200 gives a project's threads `translate_text`. Neither is installed until asked for: the library's exact
  versions are in `speech-requirements.txt`, the models go to the Hugging Face cache, or are used from it. "Text from
  pictures and scans" (PP-OCRv6, `ocr-requirements.txt`, about 0.4 GB) reads a photo or a scanned PDF (its first 100
  pages) for a model that cannot see. Nothing is sent anywhere. All run
  on the CPU. NLLB's licence (CC BY-NC 4.0) does not allow commercial use.
- **Its look**: the name and the tagline are in `brand.py` and can be changed in Settings, the logo is
  `logo.png`, the colours are the `--accent` values at the top of `index.html`.
- **Language**: the page is in English, whatever the browser's language, and the model is told English, or an
  "Answer language" chosen in Settings, which is also put at the end of each message sent.
- **Skills**: `/name` turns one of the gateway's Agent Skills on for the conversation; a project's
  new threads take the coordinator's.
- **Pictures**: in vision chat, the browser limits the longest side of each image to
  1280 px. To edit a picture, choose a model with `image_editing`, attach one PNG, JPEG
  or WebP, and describe the change. Regenerate sends the same original file again.
  A text prompt alone generates a new image.
  The gateway accepts up to 32 MiB per request by default, including base64 encoding
  (`COLI_MAX_BODY`). Large references can fill the browser's conversation storage.
  If a conversation no longer fits, reloading restores only the last version that fit.
- **Documents**: "attach a document" (or a file dropped on the chat) reads a PDF, a Word
  (`.docx`), OpenDocument (`.odt`, `.ods`, `.odp`), PowerPoint (`.pptx`) or Excel (`.xlsx`) file,
  an EPUB, an RTF, a web page or any text file (`docs.py`, and the gateway's `documents.py`;
  `POST /doc/extract`, this page only) and puts its text in the message, with the
  file's name; the message shows it as a chip. A PDF's pages without text (scans) come as
  pictures, at most 6, for a model with a vision tower; a PDF needs PyMuPDF or pypdf, and
  pypdf reads text only. The old binary formats (`.doc`, `.xls`, `.ppt`) are refused with the
  way forward. At most 80 MB a file.
- **Expert map**: one card per transformer block, its experts in a grid, colored by where
  they live (RAM or VRAM) and by what this answer used. Engines that send per-step frames
  light the experts each step routes (`/experts?since=N`).
- **Monitor**: the turn in flight (reading the prompt or writing, tokens, tok/s over the
  last 32 tokens) and the box (RAM, the engine's RSS and CPU, load), from `/health`.
- **Profiling**: where each turn's time went, from `/profile`.
- **System One**: a decision with a probability, `POST /v1/systemone`.
- **Coding agents** (Settings, "Agents"): Pi, Codex, Claude Code, opencode, OpenClaw and
  Hermes, found on this machine and opened in a new terminal window already pointed at
  colibri, through their own options and environment (Windows and WSL, with the UI in WSL or
  on Windows itself; from Windows, a WSL agent needs WSL to reach the server on 127.0.0.1,
  `networkingMode=mirrored`). Codex speaks
  only the Responses API: `responses_shim.py` translates it to the gateway's chat API.
- **Web search**: with it on, the model can search and read pages before it answers
  (`web.py`), and decides itself when and what to search; a small model does so more often
  with reasoning on. Results from a SearXNG instance when `--searx URL` or `COLIBRI_SEARX`
  names one, else DuckDuckGo's plain HTML results (no key), its lite page where the first
  answers with its bot check; the pages' readable text only, at public addresses only.
- **Mascot**: the hummingbird follows the turn (reading, reasoning, writing, done, stopped).

- **Models**: what fits the machine the gateway runs on and how fast it would go, each model
  three ways (all in RAM, with the GPU, the experts streamed from the SSD); the models on its
  disk, our catalog and a search over the GGUFs on Hugging Face that colibri reads, with each
  variant's own estimate (`models.py`).

## The Models page

Everything on it is read on the machine that runs it: the CPU, the RAM, the GPUs and the free
disk from colibri's own probe (the one `coli setup` uses), the RAM bandwidth (numpy, when it is
there) and the SSD's random direct reads (Linux) measured there; "Measure again" repeats both
while the engine is idle. A speed is either **measured**, the median of the gateway's own
finished turns with that model, on the CPU or with the GPU, or an **estimate**: the bytes a
token reads (the dense part plus k of E experts, from the tensor headers, read over HTTP without
downloading anything) over the measured bandwidth. A dedicated GPU gets no estimate until it is
measured; an integrated one only for the engines `coli setup` runs on it, with the ratio
measured on a Radeon 780M on that GPU alone.

It runs inside `coli ui` when the gateway is on the same machine (`--backend` on 127.0.0.1, the
default). Models are looked for in `--models-dir` (repeatable), else in the folder `coli setup`
uses (`~/colibri-models`), and in the folder of the model the gateway serves; downloads go to the
first. With the gateway on another machine, run the service there and point `coli ui` at it:

```
python3 ui/models.py --backend http://127.0.0.1:8000     # on the engine's machine, 127.0.0.1:8791
coli ui --backend http://BOX:8000 --models-backend http://127.0.0.1:8791   # through an ssh tunnel
```

"Use" restarts the running `coli serve` with its own command, folder and environment, only
`--model` changed ("Use with the GPU" and "Use the CPU only" turn the GPU on or off); when the new
model does not start, the previous one is started again. The process is found through /proc,
so switching works on Linux (and WSL); elsewhere the page says how to restart it by hand.

## Safety

The server listens on 127.0.0.1. `/agents` answers only this page (its own Host and Origin,
and a header of its own on a POST), and launches only an agent from its list, with a model
the gateway lists, a folder that exists and an API key of plain characters. `/web/` and
`/models/` answer only this page too; `/web/` opens public addresses only, and `/models/`
switches only to a folder under its models folders and stops only a `coli serve` process. API keys stay in the browser and in the
agents' own environment. What leaves the machine: the chat to the gateway, and with web search
on, the query to the search engine and the pages the model chooses to read.
