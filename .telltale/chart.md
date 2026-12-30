# Telltale chart — colibri / Nightjar console

## What this is
The colibri console (`ui/index.html`): a single-file web UI for a local LLM
engine, served on localhost and used in a desktop browser on a laptop or a
server. Pointer-first and responsive; it is not a touch/phone app.

## Platforms
- Desktop web, pointer-first. Judge it as a web app, not a mobile one.

## Brand
- Accent / activity colour is a teal (`rgb(95 215 215)`), used to mark live
  state (an active engine block's glow). Not the stock AI violet. Keep.
- Agent icons in `AGENT_ICONS` are third-party product logos (Pi, Codex,
  Claude, opencode, …). Their SVG gradients are the logos themselves. Keep.

## Accepted exceptions (ignoreRules in config.json)
- `hover-only` — mobile-only rule; this is a desktop console. Every
  reveal-on-hover control (`.convdel`, `.tdone`, `.webchip__x`) is paired
  with `:focus-within`, so it is reachable by keyboard and by tap-focus.
- `status-dot` — every dot here is a labelled status indicator (status
  badges with text, task/now-playing dots) or the three-dot loading
  animation; never colour alone.
- `template-punctuation` — the `·` middots are separators in dense technical
  readouts (`VRAM · RAM · Disco esperti`) and in i18n translation tables,
  not arrows glued to button labels.

## Per-line keeps (telltale-ignore in ui/index.html)
- `slop-gradient` on `AGENT_ICONS` — vendor logos (see Brand).
- `glow-shadow` on `.blk.on` — the glow intensity encodes live activity
  (`--glow`), so colour here carries data, not decoration.
- `decorative-pulse` on `.pill[data-s="gen"]` / `.tdot[data-s="run"]` — the
  pulse runs only while generating/running, i.e. only what is live.
- `animate-layout` on the rail transition (one-shot sidebar collapse) and the
  determinate progress fills; `scaleX` would distort `border-radius:inherit`.
- `invented-stat` on `#gaugePct` — a `0%` placeholder filled by JS from real
  data.
- `heavy-weight` on `.filetag` — a compact file-type chip, not display text.

## Visits: on
