---
title: Pitch Me — Claude Code plugin for narrated audio plan walkthroughs
type: feat
date: 2026-05-22
status: deepened
brainstorm: docs/brainstorms/2026-05-22-pitch-me-plugin-brainstorm.md
deepened_on: 2026-05-22
---

# feat: Pitch Me plugin (TTS for plan docs)

## Enhancement Summary

**Deepened:** 2026-05-22.
**Review agents that contributed:** kieran-python-reviewer, security-sentinel,
code-simplicity-reviewer, architecture-strategist, performance-oracle,
agent-native-reviewer, pattern-recognition-specialist, claude-code-guide.

### Key changes from the deepen pass

1. **Plan resolution moves fully to the slash command (Claude).** Helper accepts
   only `--plan <absolute-path>`; no fuzzy logic in Python. Removes a class of
   "two implementations drift" bugs.
2. **`preflight` split into `doctor` (read-only) + `init` / `reconfigure`
   (wizard).** `doctor --json` is idempotent and safe in CI; the wizard is a
   distinct subcommand the slash command invokes only when needed.
3. **Concurrent chunk synthesis** via `ThreadPoolExecutor` (4 workers for
   OpenAI, 2 for ElevenLabs). Cuts deep-pitch wall-clock by ~60% with ~30 LOC.
4. **Per-provider cost ceilings.** Scalar `max_cost_usd = 0.25` would
   interrupt every ElevenLabs run (typical ~$2.20). New per-provider map
   defaults: OpenAI `0.25`, ElevenLabs `3.00`, `say` `0`.
5. **Headless invocability.** Global `--non-interactive` and `--json` on every
   subcommand. Env-var bootstrap (`PITCH_ME_PROVIDER`, `PITCH_ME_VOICE`, etc.).
   Makes the helper usable from CI, MCP, or any external agent.
6. **Secret-scan pattern set expanded** beyond the original 5: Anthropic
   `sk-ant-`, GitHub `gh[poursABC]_` and fine-grained PAT, Stripe `sk_live_`,
   Slack `xox[abprs]-`, Google `AIza`, generic JWT `eyJ`, basic-auth URLs,
   PEM blocks, plus Shannon-entropy ≥ 4.5 fallback on 32+ char tokens near
   `key|secret|token|password|bearer` keywords.
7. **Key handling hardened.** `getpass.getpass()` (no echo) for wizard entry,
   `*_API_KEY` scrubbed from subprocess env when spawning ffmpeg/afplay,
   `Authorization:` / `xi-api-key:` redacted from any logged response, server
   messages truncated to 500 chars, atomic config write with `O_NOFOLLOW` +
   `chmod 0o600` before `os.replace`.
8. **Pitch-script frontmatter trimmed.** `schema: 1` added (versionable
   contract). `<pause:Xs>` cue translation **dropped** — periods and paragraph
   breaks pace TTS well enough; revisit if needed. `provider_hint` /
   `voice_hint` **dropped** (covert override channel into config-managed state).
9. **Slash command reordered for latency.** Short synth runs in background while
   the deep script is being written, then `wait` for short and play. Saves
   ~8–14s wall-clock typical.
10. **Audit log + per-plan consent re-prompt.** Append-only
    `~/.config/pitch-me/audit.log` (mode 0600) records each cloud call.
    Wizard's "your plan text will be sent" consent is captured per content
    hash; re-prompted when the hash changes.
11. **Plugin layout aligned exactly to the compound-engineering reference**
    (field order in `plugin.json`, command frontmatter shape, plain H1 in body,
    "Note: current year is 2026" line, two `<thinking>` blocks, closing
    "NEVER" directive, triple-update rule in `CLAUDE.md`).
12. **Explicit deferral list.** See "Decisions From the Deepen Pass" at the
    bottom. Lockfile, Keychain, `--from-script`, `--voices`, MCP server,
    voice-preview, pause-cue translation, config schema versioning, Provider
    ABC class hierarchy: all considered, all deferred or rejected for v0.1
    with reasoning.

---

## Overview

`pitch-me` is a single-command Claude Code plugin that converts a plan
markdown file into two narrated audio "pitches" — a 60-second elevator and a
3–8 minute deep walkthrough — so users can digest complex plans by listening
while away from the keyboard. It composes with
`/compound-engineering:workflows:plan` (auto-detecting the newest plan in
`docs/plans/`) but works on any plan-shaped markdown file.

The architecture splits responsibility cleanly: the slash command leans on
Claude to do the creative work (read the plan, write two narration scripts
with repo context, resolve fuzzy plan refs, ask disambiguation questions),
and a tiny Python helper handles deterministic plumbing (TTS API calls,
sentence-boundary chunking, ffmpeg concat, playback, first-run config wizard,
idempotency hashes, secret scanning, audit logging).

## Problem Statement

Plan documents from `/workflows:plan` (or any equivalent design doc) are
information-dense — they're written to be skim-resistant, not absorbable on
the first read. The user has to re-read them multiple times to internalise
the approach, the phases, the risks, and the open questions. This is most
acute when the user is the *reviewer* of someone else's plan, or returning
to their own plan after a context switch.

Listening to a tight pitch is a low-cognitive-load way to load context — on
a walk, in transit, between meetings. Today there's no in-Claude-Code path
for that; users would have to copy the plan into a separate TTS tool,
manually summarise it, pick a voice, deal with chunking long text, manage
two API services, and figure out playback. Each step is friction enough to
kill the workflow.

`pitch-me` collapses all of it into a single `/pitch-me` invocation that
respects the user's choice of TTS provider, plays the short pitch
immediately, and saves the deep walkthrough for replay on the device of
their choice.

## Proposed Solution

A single-command Claude Code plugin distributed via the existing plugin
marketplace pattern.

**The flow (deepen-pass reordering — short synth runs in background while deep script is being written):**

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant CC as Claude (slash command)
    participant H as Helper (Python)
    participant TTS as TTS provider
    participant FS as .pitches/ dir

    User->>CC: /pitch-me [path-or-fuzzy-name]
    CC->>FS: resolve plan (Claude-side; fuzzy / newest / explicit)
    CC->>H: doctor --json
    H-->>CC: { python, ffmpeg, player, config, plan } OK
    CC->>CC: write short.md script
    CC->>FS: save .pitches/<slug>-short.md
    CC->>H: synth --variant short (background)
    Note over H,TTS: short-script chunks → concurrent TTS calls
    CC->>CC: write deep.md script (overlaps with short synth)
    CC->>FS: save .pitches/<slug>-deep.md
    CC->>H: synth --variant deep (background)
    Note over H,TTS: deep chunks → ThreadPoolExecutor(max_workers=4)
    CC->>H: wait short, then play --variant short
    H-->>User: 🔊 playing short pitch
    CC-->>User: deep pitch path printed (synth continues)
```

**The artifacts:**

> **Repo naming:** The local development folder remains
> `claude-code-pitch-me-plugin/` for continuity; the **public GitHub repo
> is `agent-pitch-me`** (shorter, tool-agnostic — Claude Code, Codex, and
> any future agent can consume it under that name without misleading
> branding). All install commands below reference the public name.

```
agent-pitch-me/                 # public GitHub repo name
├── .claude-plugin/
│   ├── plugin.json             # plugin manifest
│   └── marketplace.json        # self-marketplace manifest (single-repo pattern)
├── commands/
│   └── pitch-me.md             # the slash command (the "writer")
├── pitch_me/                   # importable Python package
│   └── __init__.py             # the helper — single readable file (the "plumber")
├── docs/
│   ├── brainstorms/2026-05-22-pitch-me-plugin-brainstorm.md
│   ├── plans/2026-05-22-feat-pitch-me-plugin-plan.md
│   └── solutions/              # populated as we hit gotchas, via /workflows:compound
├── examples/
│   └── sample-plan.md          # used in README walkthrough
├── tests/
│   └── test_pitch_me.py        # stdlib unittest, network-free
├── AGENTS.md                   # Codex / non-Claude-Code agent contract
├── pyproject.toml              # enables `pipx install git+https://...`; [project.scripts] pitch-me = "pitch_me:main"
├── .gitignore
├── CHANGELOG.md
├── CLAUDE.md
├── LICENSE
└── README.md
```

**Why `pitch_me/__init__.py` instead of `scripts/pitch_me.py`:** moving to
a one-file Python *package* (rather than a one-file script) preserves the
"single readable file" architecture goal from the deepen pass while
letting `pyproject.toml` declare a `[project.scripts]` entry point — so
`pipx install` from GitHub produces a working `pitch-me` CLI without any
restructuring later. The plugin's slash command invokes the helper via
`PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me …`, which is
PATH-independent and deterministic.

## Distribution & Consumption

The plugin is designed for **three consumption paths** so the same helper
serves Claude Code users, Codex / non-Claude-Code agents, and any CI or
automation flow. All three share the same `pitch_me/__init__.py` code; the
difference is only how they invoke it.

### Path 1 — Claude Code (slash command)

Self-contained marketplace pattern: the plugin repo *also* publishes a
`marketplace.json`, so users add the repo once as a marketplace and the
`pitch-me` plugin appears in their `/plugin install` menu.

`.claude-plugin/marketplace.json` (single-repo pattern):

```json
{
  "name": "agent-pitch-me",
  "owner": {
    "name": "Ben Bowler",
    "email": "ben@benbowler.com",
    "url": "https://github.com/benbowler"
  },
  "plugins": [
    {
      "name": "pitch-me",
      "source": ".",
      "description": "Generate narrated audio pitches from plan markdown."
    }
  ]
}
```

**Install (from any Claude Code session):**

```
/plugin marketplace add benbowler/agent-pitch-me
/plugin install pitch-me
```

After install, `/pitch-me` is available anywhere. The slash command
internally invokes the helper as:

```bash
PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me <subcommand> [flags]
```

PATH-independent, deterministic, and doesn't require the user to have
`pipx`-installed anything.

### Path 2 — Codex / non-Claude-Code agents (standalone CLI)

`pyproject.toml` declares a `pitch-me` entry point so the helper installs
as a normal CLI tool — usable from any shell, by any agent, in any
project.

**Minimal `pyproject.toml`:**

```toml
[project]
name = "agent-pitch-me"
version = "0.1.0"
description = "Generate narrated audio pitches from plan markdown."
requires-python = ">=3.11"
license = "MIT"
authors = [{ name = "Ben Bowler", email = "ben@benbowler.com" }]
keywords = ["tts", "audio", "plans", "claude-code", "codex", "agents"]

[project.scripts]
pitch-me = "pitch_me:main"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
```

**Install (any terminal):**

```bash
pipx install git+https://github.com/benbowler/agent-pitch-me
pitch-me synth --plan ./docs/plans/foo.md --variant short --json
```

Because every subcommand supports `--non-interactive` + `--json` + env-var
bootstrap (deepen pass), Codex (or any external agent) can drive the full
pipeline via Bash with no TTY assumptions.

**`AGENTS.md` at the repo root** advertises the CLI contract to Codex
(which respects `AGENTS.md` in cwd). It documents subcommands, exit codes,
env vars, and the JSON output shape — so Codex picks up the tool without
manual prompting.

### Path 3 — MCP server (deferred to v0.2)

Once v0.1 ships and the CLI shape is proven, a thin MCP wrapper exposes
`synthesize_pitch(plan_path, variant) → audio_path` to any MCP-capable
agent (including Codex and Claude.ai). The `--json` + `--non-interactive`
foundation in v0.1 makes this a ~30-line wrapper.

### Install matrix

| Consumer | Install command | Invocation |
|---|---|---|
| Claude Code user | `/plugin marketplace add benbowler/agent-pitch-me` then `/plugin install pitch-me` | `/pitch-me` |
| Claude Code user (SSH) | `/plugin marketplace add git@github.com:benbowler/agent-pitch-me.git` then `/plugin install pitch-me` | `/pitch-me` |
| Codex (in any repo) | `pipx install git+https://github.com/benbowler/agent-pitch-me` | `pitch-me synth --plan … --json --non-interactive` |
| CI / cron | `pipx install …` (same) | `PITCH_ME_PROVIDER=openai PITCH_ME_NON_INTERACTIVE=1 pitch-me synth …` |
| MCP agent (v0.2) | (MCP marketplace) | `tools.synthesize_pitch(...)` |

## Technical Approach

### Architecture

**Two-process split — Claude is the writer, Python is the plumber.**

Boundary clarifications from the deepen pass:

- **Plan resolution lives entirely in the slash command** (Claude). Fuzzy
  match, AskUserQuestion disambiguation, newest-by-mtime — all LLM-natural
  tasks. The helper accepts only `--plan <absolute-path>` and raises
  `PlanNotFoundError` if missing.
- **First-run wizard lives in the helper** as its own subcommand (`init` /
  `reconfigure`). The slash command calls `doctor --json` first, and if the
  doctor reports `config: missing` the slash command invokes `init` (or
  fails with a clear error in `--non-interactive` mode).
- **Provider implementations are plain functions, not an ABC.** Three
  functions sharing the signature
  `synth_chunk(text: str, voice: str, out_path: Path, cfg: Config) -> None`,
  dispatched via `PROVIDERS: dict[str, Callable]`. No factory, no base
  class, until a third concrete provider lands.

The helper exposes these subcommands:

| Subcommand | What it does |
|---|---|
| `doctor [--json]` | Read-only validation: Python ≥ 3.11, ffmpeg on PATH (cloud providers only), audio player available, config file present, `.pitches/` ready, `.gitignore` includes `.pitches/`. Idempotent. JSON output on `--json`. Safe in CI. Exits 0 / 7. |
| `init` *(alias `reconfigure`)* | Interactive first-run wizard. Prompts for provider, key (via `getpass`), voice. Writes `~/.config/pitch-me/config.toml`. Exits 2 in `--non-interactive` mode. |
| `synth --plan <abs> --variant {short,deep} [--force] [--allow-secrets] [--json]` | Read `.pitches/<slug>-<variant>.md`, validate frontmatter, secret-scan, chunk on sentence boundaries (~3500 chars), call provider concurrently (4 workers OpenAI / 2 ElevenLabs), concat via `ffmpeg -f concat`, atomic-write to `.pitches/<slug>-<variant>.{mp3,m4a}`. Idempotent via content hash. |
| `play --plan <abs> --variant {short,deep} [--no-play] [--json]` | Detect player (`afplay`/`mpv`/`mpg123`/`ffplay`/`paplay`), play foreground so Ctrl-C stops cleanly. `--no-play` and `PITCH_ME_NO_PLAY=1` short-circuit and print path. |

**Global flags on every subcommand:**

- `--json` — emit a single JSON line and exit. Default human-prose output.
- `--non-interactive` — never prompt; fail with structured error if a prompt
  would be needed. Also enabled by `PITCH_ME_NON_INTERACTIVE=1`.
- `-v` / `--verbose` — bump logging to DEBUG.

`--from-script`, `--voices`, MCP support, Keychain integration, and a
`write-script` agent-driver entrypoint are explicitly deferred to v0.2 (see
"Decisions From the Deepen Pass").

### Pitch script schema

The slash command writes each script to a strict, versioned markdown
template that the helper can chunk and synthesize reliably. The script is
the *only* thing that hits TTS — raw plans (with code fences, mermaid
diagrams, file:line refs) never do.

`.pitches/<slug>-short.md`:

```markdown
---
schema: 1
slug: <slug>
variant: short
plan: docs/plans/<plan-file>.md
target_seconds: 60
target_words: 150
---

# Short pitch — <Title>

<150-ish word narration. Plain English. Numbers spelled out. No code,
no file paths, no markdown syntax, no mermaid, no URLs.>
```

Deep follows the same shape with `variant: deep`, `target_words: 600–1200`,
and a body broken into prose paragraphs:
*Overview* → *Why this matters* → *The approach* → *Phases* → *Risks* →
*Open questions*.

**Frontmatter validation** (deepen): helper validates with a strict
allow-list of keys; unknown keys fail with line number. `provider_hint` and
`voice_hint` are **not** in the allow-list — provider/voice selection
belongs in config and CLI flags, not in scripts Claude wrote.

**Pause cues:** `<pause:Xs>` and per-provider translation were considered
and **dropped** for v0.1. Periods and paragraph breaks pace TTS well; add
this only when a real user complains.

### TTS providers

| Provider | Endpoint | Default model | Default voice | Output | Notes |
|---|---|---|---|---|---|
| OpenAI | `POST /v1/audio/speech` | `gpt-4o-mini-tts` | `nova` | `mp3` | `instructions: "Warm, conversational, like explaining to a teammate."`. Falls back to `tts-1-hd` if model unavailable. 4096 char/request. **4 concurrent workers.** |
| ElevenLabs | `POST /v1/text-to-speech/{voice_id}` | `eleven_multilingual_v2` | Rachel (`21m00Tcm4TlvDq8ikWAM`) | `mp3_44100_128` | Accepts voice *name* (resolved via `/v2/voices`, cached). ~5k chars/req lower tiers. **2 concurrent workers.** |
| macOS `say` | local binary | n/a | `Samantha` | `.aiff` → `.m4a` via `afconvert -f m4af -d aac` | No MP3 native; .m4a output. No network — free, offline, instant. **Sequential.** |

**Chunk concurrency** (deepen, performance reviewer's #1 recommendation):

```python
# In synth_variant(), conceptual:
with concurrent.futures.ThreadPoolExecutor(
    max_workers=PROVIDER_CONCURRENCY[cfg.provider]  # openai=4, elevenlabs=2, say=1
) as pool:
    futures = {
        pool.submit(_synth_one_chunk, chunk, cfg): chunk
        for chunk in chunks
    }
    results = {f.result().index: f.result() for f in futures}
# Concat in chunk order
ordered = [results[i].path for i in range(len(chunks))]
ffmpeg_concat(ordered, out_path)
```

A 3-chunk deep pitch collapses ~15s → ~5s on OpenAI. ChunkResults write to
the per-chunk cache independently so a 429 on chunk 2 doesn't waste chunks
0 / 1 / 3 / 4.

### Config

`~/.config/pitch-me/config.toml` (mode `0600`, parent dir `0700`):

```toml
provider = "openai"
voice = "nova"
model = "gpt-4o-mini-tts"
instructions = "Warm, conversational, like explaining to a teammate."

[max_cost_usd]
openai = 0.25
elevenlabs = 3.00
say = 0.0
```

**Deepen changes:**

- `schema = 1` field **dropped** for v0.1.0. Adds zero value before v2; we'll
  add a migration when a v2 actually exists.
- `allow_cloud_for_sensitive` **dropped** (security reviewer flagged it as
  dead config). Replaced with per-plan consent re-prompt logic (below).
- `keychain = true` **dropped** for v0.1. Keychain support is deferred to
  v0.2 — env vars + config file cover the personal-use case.
- `max_cost_usd` is now a **per-provider table**, not a scalar. The original
  scalar `0.25` was calibrated for OpenAI and would have interrupted every
  ElevenLabs run.

**API key resolution order:**

1. `OPENAI_API_KEY` / `ELEVENLABS_API_KEY` from environment.
2. `openai_api_key` / `elevenlabs_api_key` field in the config TOML (the
   wizard offers to store there; defaults to declining and only env).
3. `macOS Keychain` — *deferred to v0.2*. Documented in README as "if you
   want this, set the env var in your shell init for now".

**Config file write hardening** (security):

- `tempfile.NamedTemporaryFile(dir=config_path.parent, delete=False)`
- `os.chmod(tmp, 0o600)` *before* `os.replace`
- Parent directory created with `os.makedirs(..., mode=0o700, exist_ok=True)`
- `os.lstat` parent and refuse if it's a symlink or not owned by `os.geteuid()`
- `os.O_NOFOLLOW` when reopening

### First-run wizard (in the helper, TTY)

Triggered when the slash command calls `init` (because `doctor` reported
`config: missing`).

1. **Privacy notice (single block, mandatory read):** "The text of your
   pitch (a narration script Claude writes from your plan — never the raw
   plan) will be sent to the provider you pick. `say` is local-only and
   sends nothing." Show the OpenAI / ElevenLabs data-processing URLs.
2. Prompt: provider (`1` OpenAI / `2` ElevenLabs / `3` macOS `say`).
3. If cloud provider chosen and no env key present: prompt for the API key
   with **`getpass.getpass()`** (no echo, no shell history). Validate with
   a tiny test call (one short word) before saving. Ask whether to store
   the key in the config TOML or only in env (default: only env; user must
   opt in to config storage with an explicit "yes I want it on disk").
4. Prompt: voice (list 5 curated voices for the provider with a one-line
   description each). **Drop voice-preview** (simplicity reviewer — adds a
   round-trip; user hears the voice 5s later in the real pitch).
5. Write config atomically (see hardening above).
6. Print: "you can change this any time by re-running the slash command's
   `reconfigure` option, or directly with
   `PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me reconfigure`
   (or `pitch-me reconfigure` if pipx-installed)".

**Per-plan consent re-prompt:** before each cloud synthesis, the helper
hashes the script content and checks `~/.config/pitch-me/consent.toml`. If
the (plan, hash) pair has been approved before, proceed silently. If hash
has changed since last approval (plan was edited), re-prompt with the diff
summary. `--allow-secrets` shortcuts this.

### Plan resolution (slash-command side)

All resolution lives in `commands/pitch-me.md` and is driven by Claude. The
helper sees only `--plan <absolute-path>`.

```
$ARGUMENTS interpretation:

(empty)           → newest docs/plans/*.md by mtime; fallback to newest
                    docs/brainstorms/*.md; error if neither exists with
                    "no plans found; pass an explicit path"

contains '/' or
ends '.md'        → resolve as-is; error if missing

bare token        → fuzzy match against docs/plans/*.md (filename + YAML
                    frontmatter title, case-insensitive substring):
                      0 matches → print 3 newest, exit 1
                      1 match   → use it
                     >1 matches → AskUserQuestion numbered list
```

Resolved path passed to helper as absolute path. Helper does no fuzzy
logic, no AskUserQuestion, no `docs/plans/` discovery. This is the single
biggest architectural fix from the deepen pass — it eliminates a
duplicate-implementation seam.

### Safety: secrets scan

Before any cloud TTS call, the helper greps the pitch script (not the
plan) for high-confidence secret patterns. The pattern set was expanded
based on the security review (the original 5 missed Anthropic, GitHub
fine-grained PATs, Stripe, Slack, Google, and JWTs — all common in 2026):

```python
SECRET_PATTERNS = {
    "openai":       r"sk-[A-Za-z0-9]{20,}",
    "anthropic":    r"sk-ant-[A-Za-z0-9_\-]{95,}",
    "github_pat":   r"github_pat_[A-Za-z0-9_]{82}",
    "github_token": r"gh[pousr]_[A-Za-z0-9]{36,}",
    "stripe_live":  r"sk_live_[A-Za-z0-9]{24,}",
    "stripe_rk":    r"rk_live_[A-Za-z0-9]{24,}",
    "stripe_whsec": r"whsec_[A-Za-z0-9]{32,}",
    "slack":        r"xox[abprs]-[A-Za-z0-9-]{10,}",
    "google":       r"AIza[0-9A-Za-z\-_]{35}",
    "google_oauth": r"1//[0-9A-Za-z\-_]{43,}",
    "jwt":          r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.",
    "aws":          r"AKIA[0-9A-Z]{16}",
    "pem":          r"-----BEGIN [A-Z ]+PRIVATE KEY-----",
    "basic_auth":   r"https?://[^/\s:]+:[^/\s@]+@",
}
```

Plus a fallback **Shannon entropy ≥ 4.5 check** on tokens ≥ 32 chars that
appear within 3 tokens of `key|secret|token|password|bearer|api`.

Escape hatches:

- `# pitch-me:ignore-next-line` inline comment in the script source skips
  the next physical line. Lets Claude or the user explicitly mark
  intentional examples.
- `--allow-secrets` per-run override (broad — for emergency use).
- Per-pattern allow (`--allow-secret=stripe`) is **deferred to v0.2**.

`--list-secrets` dry-run mode (deferred to v0.2) will show what matched
without sending.

`say` provider is exempt from secrets scan (local-only).

### Audit log

`~/.config/pitch-me/audit.log` (append-only, mode `0600`). One line per
cloud TTS call:

```
2026-05-22T14:31:02Z provider=openai model=gpt-4o-mini-tts voice=nova \
  plan=docs/plans/2026-05-22-feat-foo-plan.md variant=short chunks=1 \
  bytes=900 cost_usd=0.014 script_sha256=ab12...
```

Users can see exactly what left their machine, when, at what cost. Never
includes the script body — only its hash.

### Idempotency & caching

For each `(script_sha256, provider, voice, model, api_key_fingerprint)`
tuple, the helper checks if `.pitches/<slug>-<variant>.<ext>` already
exists with a matching `.meta.json` sidecar. If so, skip synthesis and
report the cached path. `--force` overrides. Including
`api_key_fingerprint` (first 4 chars of SHA256 of the key) prevents
cross-user cache reuse on shared machines (security reviewer's gap).

Per-chunk audio cached in
`.pitches/.cache/<slug>-<variant>/chunk-NN.<ext>` so a 429 mid-deep doesn't
waste already-paid-for chunks; next run resumes from chunk N+1. The cache
was kept (not cut by simplicity) because both the architecture and
performance reviews independently validated it — it's a ~5ms disk write per
chunk for up to $0.50 of ElevenLabs spend protection.

`.pitches/` is created with mode `0700` (security: the audio is the plan
in another form; never world-readable).

**Lockfile for concurrent runs: dropped for v0.1.** Simplicity reviewer
right that it's a theoretical concern. Add it if a real user hits it.

### Retry & error handling

A **plain helper, not a decorator**:

```python
def with_retries(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    delays: tuple[float, ...] = (1.0, 4.0, 15.0),
    retry_on: tuple[type[Exception], ...] = (TransientProviderError,),
) -> T:
    ...  # jittered delays, log each attempt
```

Per kieran's review: decorators on provider functions hide retry policy
from the call site, which is where cost is reasoned about. Inline
`with_retries(lambda: _post_openai(chunk, cfg))` is honest.

**Error class hierarchy** (top-level dispatch in `main`):

| Class | Exit code | When |
|---|---|---|
| `PitchMeError` | 1 | Base |
| `ConfigError` | 2 | Missing/invalid config; wizard required |
| `PlanNotFoundError` | 3 | `--plan` path missing |
| `ProviderError` | 4 | HTTP 4xx / 5xx (with redacted message) |
| `SecretDetectedError` | 5 | Refused due to scan |
| `CostCeilingError` | 6 | Over per-provider `max_cost_usd` |
| `DependencyMissingError` | 7 | ffmpeg / player / Python version |

`sys.exit` only at the entry point; everything else raises.

**Key-leak hardening:**

- `Authorization:` and `xi-api-key:` headers **redacted** from all logged
  bodies and error messages. Server response bodies truncated to 500 chars.
- Subprocess calls to `ffmpeg`, `afplay`, `afconvert`, etc. spawn with a
  scrubbed env (`{k: v for k, v in os.environ.items() if not (k.endswith('_API_KEY') or k == 'OPENAI_API_KEY' or k == 'ELEVENLABS_API_KEY')}`).
- Keys never appear in CLI args (no `--api-key` flag); env or wizard only.
  Means keys are never in `ps auxe`.

### Cost guardrail (per-provider)

For each synth, the helper estimates cost from `len(script)` × the
provider's rate constant, then compares to `cfg.max_cost_usd[provider]`.

| Provider × model | 2026 rate | Typical short+deep (~7.4k chars) | Default ceiling |
|---|---|---|---|
| OpenAI `gpt-4o-mini-tts` | ~$0.015/1K chars | ~$0.11 | $0.25 |
| OpenAI `tts-1-hd` | ~$0.030/1K chars | ~$0.22 | $0.50 |
| ElevenLabs `eleven_multilingual_v2` | ~$0.30/1K chars (Creator) | ~$2.20 | $3.00 |
| macOS `say` | $0 | $0 | $0 (no-op) |

Above ceiling: prompt to confirm (interactive); fail with
`CostCeilingError` exit 6 (non-interactive). The chosen model is printed
in the prompt. `PITCH_ME_MAX_COST_<PROVIDER>=...` env vars override the
config per-call.

Rate constants live in `pitch_me/__init__.py:PROVIDER_RATES`, each tagged
with a `last_verified: 2026-Q2` ISO date. Quarterly review during release
prep.

### Implementation Phases

#### Phase 1: Foundation (1–2 sessions)

Deliverables:

- **`.claude-plugin/plugin.json`** with field order matching the
  compound-engineering reference exactly: `name` ("pitch-me"), `version`
  ("0.1.0"), `description`, `author` (object: `name`, `email`, `url`),
  `homepage` (`https://github.com/benbowler/agent-pitch-me`),
  `repository` (`https://github.com/benbowler/agent-pitch-me`), `license` ("MIT"),
  `keywords`.
- **`commands/pitch-me.md`** with:
  - Frontmatter: `name: pitch-me`, `description: ...`,
    `argument-hint: "[plan path or fuzzy name; empty = newest in docs/plans/]"`
    (quoted, bracketed). **No `allowed-tools` field** — no
    compound-engineering reference command declares one.
  - Body: plain H1 (no emoji), "**Note: The current year is 2026.**" line
    near the top, `<plan_input> #$ARGUMENTS </plan_input>` pattern with
    empty-fallback "If empty, ask the user…" sentence, two `<thinking>`
    blocks at key decision points (plan-resolution; script-writing
    style), AskUserQuestion-based fuzzy disambiguation, post-generation
    options menu (see below), closing one-liner: **"NEVER send raw plan
    text to TTS — only the rewritten pitch scripts."**
- **Post-generation AskUserQuestion menu** (5 options + auto-provided
  "Other"):
  1. Play deep pitch now
  2. Open the pitch script in editor (`open .pitches/<slug>-deep.md`)
  3. Regenerate with a different voice (offers 3 alternatives from
     configured provider)
  4. Switch provider (`reconfigure`)
  5. Done
- **`pitch_me/__init__.py`** skeleton (single readable file inside a
  one-file package, top-down per kieran). The package layout is what
  makes `pipx install` work; the actual code is still one file.
  1. Module docstring + `__version__`
  2. Stdlib imports
  3. Constants: `PROVIDER_RATES`, `PROVIDER_CONCURRENCY`, `CHUNK_MAX_CHARS=3500`, `RETRY_DELAYS=(1.0, 4.0, 15.0)`, `SECRET_PATTERNS`, `CONFIG_PATH`, `AUDIT_LOG_PATH`
  4. Exception hierarchy (8 classes, exit codes 1-7)
  5. dataclasses: `Config` (frozen), `PlanRef`, `Chunk`, `SynthResult`
  6. Pure helpers: `slugify`, `chunk_script`, `hash_script`, `atomic_write_bytes`, `estimate_cost`, `scan_for_secrets`, `redact_for_log`
  7. IO helpers: `load_config`, `save_config`, `ensure_pitches_dir`, `ensure_gitignore_entry`, `append_audit_log`
  8. Provider functions: `synth_openai`, `synth_elevenlabs`, `synth_say`
  9. Pipeline: `synth_variant`, `play_variant`, `run_wizard`
  10. Subcommand handlers: `cmd_doctor`, `cmd_init`, `cmd_synth`, `cmd_play`
  11. CLI: `build_parser()`, `main()`
  12. `if __name__ == "__main__": sys.exit(main())`
- **`tests/test_pitch_me.py`** (stdlib unittest) covering: chunking
  algorithm (boundary, hard-cap), hash idempotency, config TOML
  round-trip with bad perms, secret-scan over all expanded patterns +
  entropy + escape-hatch comment, atomic writes, error-class exit codes,
  redaction helpers, `doctor --json` output shape, `--non-interactive`
  failure paths.
- **`LICENSE`** (MIT), **`.gitignore`** (includes `.pitches/`),
  **`README.md`** (install, first-run, troubleshooting), **`CHANGELOG.md`**
  (Keep a Changelog), **`CLAUDE.md`** (triple-update rule:
  `plugin.json` + `CHANGELOG.md` + `README.md` touched together on every
  change; the `${CLAUDE_PLUGIN_ROOT}` pattern; security guards).

Success criteria:

- `/pitch-me` invocable from a project that has the plugin installed.
- `doctor --json` correctly detects platform, missing config, missing
  `.pitches/`, missing `.gitignore` entry.
- `init` writes a valid config with `getpass`-entered keys; refuses to
  write without `O_NOFOLLOW` + 0600 in place.
- `--non-interactive` everywhere produces structured errors instead of
  prompts.
- Test suite passes on macOS and Linux (CI via GitHub Actions, matrix
  Python 3.11 + 3.12).

#### Phase 2: Core synthesis (2–3 sessions)

Deliverables:

- **OpenAI provider:** request shape with `gpt-4o-mini-tts` and
  `instructions` field, streaming response body to file, retry via
  `with_retries`.
- **ElevenLabs provider:** request shape, voice-name → ID resolution with
  cache, model param, output format `mp3_44100_128`.
- **macOS `say` provider:** subprocess call, `.aiff` → `.m4a` via
  `afconvert -f m4af -d aac`.
- **Concurrent chunking:** `ThreadPoolExecutor` with per-provider worker
  counts; preserves chunk order on concat; each chunk writes its own cache
  entry independently.
- **Sentence-boundary chunker** with hard 3500-char cap fallback.
- **ffmpeg concat path** + atomic rename; per-chunk cache directory.
- **Secret scan** with the expanded pattern set + entropy fallback +
  inline-comment escape.
- **Per-plan consent re-prompt** with hash check against
  `~/.config/pitch-me/consent.toml`.
- **Audit log** appender.
- **Per-provider cost guardrail** with interactive prompt vs
  non-interactive fail.
- **Subprocess env scrubbing** (no `*_API_KEY` to child processes).
- **Log redaction** of auth headers and truncated server bodies.

Success criteria:

- Generating short.mp3 from a 150-word script on OpenAI completes in
  < 5s end-to-end (network permitting), short auto-plays within 20s
  (script-write + synth + play first audible sample).
- Generating deep.mp3 from a 1000-word, 5-chunk script with ElevenLabs
  completes correctly with no missing audio at chunk seams. Wall-clock
  ≤ 7s with the concurrent path.
- Killing the helper mid-deep (SIGINT) and re-running resumes from the
  next unfinished chunk (chunk cache validated).
- Secret-bearing script is refused by OpenAI/ElevenLabs paths
  (`SecretDetectedError`, exit 5), allowed by `say`.
- API keys never appear in `ps auxe`, `~/.zsh_history`, error logs, or
  the subprocess env of `ffmpeg`/`afplay` (tested via subprocess capture).

#### Phase 3: Playback, polish, distribution (1–2 sessions)

Deliverables:

- **Player detection chain** (`afplay` / `mpv` / `mpg123` / `ffplay` /
  `paplay`) + Windows "print path" fallback.
- **`--no-play`, `--force`, `--allow-secrets`, `--json`,
  `--non-interactive`, `-v`** flags everywhere they apply.
- **README walkthrough** with `examples/sample-plan.md`. Includes the
  exact install commands for all three consumption paths from the
  "Distribution & Consumption" section.
- **CHANGELOG entry** for 0.1.0.
- **`.claude-plugin/marketplace.json`** (self-marketplace pattern). The
  plugin repo *is* the marketplace; users add it once and `pitch-me`
  appears in their install menu. Submitting to every-marketplace is a
  later, optional follow-up.
- **`pyproject.toml`** with `[project.scripts] pitch-me = "pitch_me:main"`
  so `pipx install git+https://github.com/benbowler/agent-pitch-me`
  produces a working `pitch-me` CLI for Codex / CI / cron use.
- **`AGENTS.md`** at repo root advertising the CLI contract (subcommands,
  flags, env vars, exit codes, JSON output shape) so Codex picks the tool
  up automatically when working in repos that have it installed.
- **GitHub repo published as `agent-pitch-me`** (tool-agnostic public
  name). Local dev folder name (`claude-code-pitch-me-plugin/`) does not
  change.
- **CI workflow** that runs the test suite on `macos-latest` and
  `ubuntu-latest` × Python 3.11 + 3.12 and verifies `--non-interactive`
  end-to-end paths.

Success criteria:

- End-to-end on macOS: `/pitch-me` on a fresh plan produces both
  artifacts; short auto-plays within 20s; deep is saved with path
  printed.
- End-to-end on Linux: same flow, no afplay, falls back to mpv; user
  gets audible playback.
- Non-interactive end-to-end works:
  `PITCH_ME_NON_INTERACTIVE=1 PITCH_ME_PROVIDER=openai PITCH_ME_VOICE=nova
  OPENAI_API_KEY=... pitch-me synth --plan $(pwd)/foo.md --variant short --json`
  emits a single JSON line and exits 0. Same result via
  `PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me synth …` inside
  Claude Code.
- README "git clone → first pitch" path takes < 2 min for someone
  with an OPENAI_API_KEY exported.

## Alternative Approaches Considered

**A. Pure markdown slash command (no helper script).** Claude writes pitch
scripts *and* makes raw `curl` calls. *Rejected* — TTS plumbing
(chunking, retries, sentence-boundary splitting, ffmpeg concat, secret
scan, idempotency) re-derived on every invocation. Wasteful, non-deterministic.

**C. Standalone CLI + thin slash command shim.** Most logic in a
`bin/pitch-me` CLI that calls the Claude API itself for script writing.
*Rejected* — duplicates what Claude Code already provides (in-context
script writing), needs another API key, adds packaging complexity for no
real reuse benefit. However, the agent-native review pushed back: shipping
`--non-interactive` + `--json` + env-var bootstrap on the v0.1 helper gives
external agents 80% of the reuse value at 10% of the complexity. Adopted.

**Two-voice podcast (host + skeptic).** Engaging but doubles TTS cost,
requires dialogue-script generation. *Deferred to v0.2.*

**Streaming TTS playback.** *Deferred.* Batch-then-play is simpler and
totally fine for 60s–8min clips. Worth revisiting if v0.3 adds chapter
markers and >15-min mode.

**MCP server in v0.1.0.** *Deferred to v0.2.* The headless CLI primitives
(`--non-interactive`, `--json`, env-driven config) ship in v0.1 and make
the plugin usable from any MCP-capable agent via a ~30-line wrapper. Build
the first-party MCP server once the CLI shape is proven by real use.

**Provider abstract base class.** *Rejected.* Three functions sharing a
signature, dispatched via a dict. Add an ABC the first time a fourth
provider lands.

**Plan resolution in the helper.** *Rejected (deepen pass).* Originally the
plan straddled both processes; moved fully to the slash command.

## Acceptance Criteria

### Functional Requirements

- [ ] `/pitch-me` with no arguments resolves the newest plan in
      `docs/plans/` and generates both pitches.
      *(slash command implements the logic; verifying once plugin is installed)*
- [ ] `/pitch-me docs/plans/foo.md` resolves an explicit path.
      *(slash command implements the logic; verifying once plugin is installed)*
- [ ] `/pitch-me "user auth"` fuzzy-matches against plan titles, with
      `AskUserQuestion` disambiguation when multiple plans match.
      *(slash command implements the logic; verifying once plugin is installed)*
- [x] First-run wizard uses `getpass.getpass()` for key entry; never
      echoes the key.
- [x] Generated short pitch auto-plays via afplay (macOS) or fallback
      player (Linux); deep pitch is saved silently with path printed.
      *(play_variant + cmd_play; full E2E verified with `say`)*
- [x] Re-running on an unchanged plan + same config skips synthesis
      and reports the cached file. *(output cache via
      `.<file>.meta.json` sidecar; verified in TestSynthVariantEndToEnd)*
- [x] `--force` re-synthesizes.
- [x] `reconfigure` re-runs the wizard.
- [x] Secret-bearing scripts are refused for cloud providers and
      surface the matched pattern name (not the secret itself).
      *(SecretDetectedError carries `pattern_name`; raised in
      `synth_variant` before any HTTP call)*
- [x] Per-chunk cache enables resume after a mid-synth failure.
      *(`.pitches/.cache/<slug>-<variant>/chunk-NN-<hash>.<ext>`;
      content-addressed so chunk reuse survives across runs)*
- [ ] `.pitches/` is auto-added to `.gitignore` on first run (with
      consent prompt). *(ensure_gitignore_entry implemented; slash-command consent in next iteration)*
- [x] `.pitches/` is created with mode `0700`; config with `0600`.
- [ ] Post-generation `AskUserQuestion` menu offers 5 options + Other.
      *(slash command implements the menu; verifying once plugin is installed)*
- [x] `PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me doctor --json`
      (and `pitch-me doctor --json` after pipx install) exits 0 with
      healthy JSON when fully configured.
- [x] Per-plan consent re-prompts when the script content hash changes.
      *(`check_consent_or_prompt` reads
      `~/.config/pitch-me/consent.toml`; `say` exempt;
      `PITCH_ME_AUTO_CONSENT=1` suppresses)*
- [x] Audit log records every cloud TTS call with timestamp, provider,
      model, voice, plan path, byte count, cost, and script hash.
      *(`append_audit_log` called from `synth_variant` for cloud
      providers only)*

### Non-Functional Requirements

- [ ] Short pitch end-to-end (script-write + synth + first audible
      sample) ≤ 20s on OpenAI `gpt-4o-mini-tts`. Deep synth runs in the
      background and is NOT included in the 20s. *(Phase 2)*
- [ ] Deep synth wall-clock with 5 chunks on OpenAI ≤ 7s (concurrent
      path). *(Phase 2)*
- [x] Helper uses Python 3.11+ stdlib only — no pip deps.
- [x] Config file mode is `0600`; parent dir `0700`; never written to
      the project repo.
- [x] All cloud calls go through `with_retries`; no silent failures.
      *(`synth_openai` and `synth_elevenlabs` wrapped via
      `with_retries(lambda: http_post_json(...))`)*
- [ ] Plugin works on macOS (full path) and Linux (with fallback
      player + ffmpeg). Windows: file-path-only mode. *(player detection
      done; full E2E in Phase 2-3)*
- [x] No raw plan content (only the pitch script) is sent to a TTS
      provider. *(architectural: slash command writes scripts; helper
      reads from `.pitches/<slug>-<variant>.md` only)*
- [x] API keys never appear in `ps auxe`, `~/.zsh_history`,
      `~/.bash_history`, error logs, or child-process env. *(getpass +
      no `--api-key` flag + scrubbed_subprocess_env helper)*
- [x] `Authorization:` and `xi-api-key:` headers are redacted from any
      logged response or error message. *(redact_for_log + tests)*
- [x] Every subcommand supports `--json` and `--non-interactive`.

### Quality Gates

- [x] `tests/test_pitch_me.py` passes on Python 3.11 *(verified locally,
      66 tests; Python 3.12 + Linux verification via GitHub Actions in
      Phase 3)*.
- [x] Test coverage on: chunking, hashing, secret scan (every expanded
      pattern + entropy + comment escape), config schema, redaction.
- [ ] `security-sentinel` and `code-simplicity-reviewer` re-run on the
      shipped code before tagging 0.1.0. *(after Phase 2 completes)*
- [x] README has a copy-pasteable install + first-run path.
- [x] README documents the exact `/plugin install` command for the
      chosen distribution path.
- [x] CHANGELOG up to date for 0.1.0 *(under `## [Unreleased]`)*.

## Success Metrics

- **Activation:** time from `git clone` to first audio playing — target
  ≤ 2 min for a user with an `OPENAI_API_KEY` already exported.
- **Cost per pitch:** ≤ $0.15 for a typical plan on `gpt-4o-mini-tts`;
  ≤ $3 on ElevenLabs `eleven_multilingual_v2`.
- **Reliability:** ≥ 99% of synth attempts succeed on first try given a
  valid key + network; failures resume cleanly via chunk cache.
- **Subjective:** the author can listen to a deep pitch once on a walk
  and explain the plan back at stand-up.
- **Trust:** zero reports of API keys leaking through `ps`, history, or
  subprocess env in the first quarter post-release.

## Dependencies & Prerequisites

- **Required at runtime (host):**
  - Python ≥ 3.11 (stdlib `tomllib`).
  - `ffmpeg` on PATH for OpenAI/ElevenLabs `.mp3` output. (`say` path
    uses macOS `afconvert`.)
  - Audio player: `afplay` (macOS, present by default) or one of
    `mpv` / `mpg123` / `ffplay` / `paplay` on Linux.
- **Required for cloud TTS:**
  - `OPENAI_API_KEY` and/or `ELEVENLABS_API_KEY`. macOS `say` requires
    nothing.
- **Build/CI:**
  - GitHub Actions matrix Python 3.11 + 3.12 on `ubuntu-latest` and
    `macos-latest`.
- **Plugin host:** Claude Code with plugin support (any 2026 release).

## Risk Analysis & Mitigation

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| User commits large MP3s to git | High | Medium | Auto-`.gitignore` `.pitches/` on first run with consent prompt. |
| Plan contains secrets that leak to a cloud TTS | Medium | High | Expanded secret-scan + entropy + `--allow-secrets`; `say` path exempt; per-plan consent re-prompt on hash change. |
| API keys leak via `ps auxe` / shell history / subprocess env | Medium | High | `getpass.getpass()` only; no `--api-key` flag; subprocess env scrub before spawning ffmpeg/afplay; `O_NOFOLLOW` + 0600 atomic write. |
| Auth header leaked in error message logging | Medium | High | Universal redaction of `Authorization:` and `xi-api-key:` in any logged body; 500-char truncation on server messages. |
| Symlink / TOCTOU on `~/.config/pitch-me/` | Low | High | Parent dir `0700`, owned by `os.geteuid()`; `os.lstat` check refuses symlink; `O_NOFOLLOW` on reopen; atomic temp-file + rename. |
| `.pitches/` audio leaks via synced folder (iCloud, Dropbox) | Medium | Medium | `0700` directory; README warns about cloud-synced repos. |
| TTS API breaks / changes pricing | Medium | Medium | Provider isolation in helper; `PROVIDER_RATES` carries `last_verified` ISO date; quarterly review. |
| User on Linux without `afplay` confused by missing audio | Medium | Medium | Player detection chain + clear "open this file" fallback; CI covers Linux. |
| Long deep pitch exhausts ElevenLabs quota mid-synth | Low | Medium | Per-chunk cache resumes; per-provider cost guardrail prompts before starting. |
| `${CLAUDE_PLUGIN_ROOT}` not set in some Claude Code versions | Low | High | `doctor` fails fast with a clear "your Claude Code version doesn't set CLAUDE_PLUGIN_ROOT" message; CLAUDE.md notes minimum version. |
| User runs `/pitch-me` outside a repo (no `docs/plans/`) | Medium | Low | Clear error with explicit-path suggestion. |
| Python < 3.11 in user env (no `tomllib`) | Low | Medium | `doctor` hard-checks Python version; clear upgrade instruction. |
| Cross-user cache reuse on shared machines | Low | Medium | Idempotency hash includes `api_key_fingerprint`; cache files refuse to be reused if owned by a different uid. |
| Audit log not configured / missing | Low | Low | `init` creates the file on first run; helper appends gracefully if missing. |

## Resource Requirements

- 4–7 focused sessions (~6–10 hours) of build time across the three
  phases, including test coverage and README.
- ≈ $1 of TTS spend for end-to-end validation on OpenAI + ElevenLabs.
- GitHub repo (already exists).
- No other infrastructure.

## Future Considerations

- **v0.2 — two-voice "podcast" mode** (host + skeptic).
- **v0.2 — `--watch` mode** that re-synthesizes when the plan file changes.
- **v0.2 — `--from-script` flag** for re-rendering hand-edited pitch
  scripts without re-prompting Claude.
- **v0.2 — `--voices` listing subcommand** with previews.
- **v0.2 — macOS Keychain integration** via `security` CLI.
- **v0.2 — First-party MCP server** wrapping the helper, so any
  MCP-capable agent can call `synthesize_pitch(plan_path, variant) →
  audio_path`.
- **v0.2 — Lockfile** for concurrent runs on the same plan, if it ever
  becomes a real concern.
- **v0.2 — `--list-secrets` dry-run** + per-pattern allow
  (`--allow-secret=stripe`).
- **v0.2 — `write-script` agent-driver entrypoint** that calls Claude API
  directly to write pitch scripts without going through the slash command
  (true headless mode).
- **v0.2 — Pause-cue translation** (`<pause:Xs>`) per provider, if
  pacing complaints appear.
- **v0.3 — Streaming playback** for >15-min equivalent runtime.
- **v0.3 — Chapter markers** in deep MP3s (one per H2 section).
- **v0.3 — Brainstorm support** symmetric to plans, first-class.
- **v0.3 — Per-section navigation** with `--skip-to risks` flags.
- **v0.4 — Google / Azure / Cartesia / Hume providers** (introduces the
  4th provider — first time a Provider ABC might be justified).
- **v0.5 — Shareable pitch links** via opt-in S3/R2 uploader.

## Documentation Plan

- **README.md** — three install paths from the "Distribution &
  Consumption" section (Claude Code marketplace, `pipx install` for
  Codex / CI, MCP placeholder for v0.2), configure, first pitch,
  troubleshooting (no audio / missing ffmpeg / secrets refused / cost
  guardrail / non-interactive use / cloud-synced folders warning).
- **AGENTS.md** — CLI contract for Codex / non-Claude-Code agents:
  subcommands, flag matrix, env vars (`PITCH_ME_*`), exit codes 1–7,
  JSON output shape per subcommand, side effects (`.pitches/` writes,
  audit log appends). Codex reads this automatically from cwd.
- **CLAUDE.md** — `${CLAUDE_PLUGIN_ROOT}` pattern note; the
  `PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me` invocation
  contract; triple-update rule (`plugin.json` + `CHANGELOG.md` +
  `README.md` touched together); security guards (`getpass`, env
  scrub, no `--api-key` flag).
- **CHANGELOG.md** — Keep a Changelog.
- **docs/solutions/** — populated as we hit non-obvious issues via
  `/workflows:compound`.
- **examples/sample-plan.md** — a representative plan used in the
  README walkthrough.

## References & Research

### Internal References

- Brainstorm: `docs/brainstorms/2026-05-22-pitch-me-plugin-brainstorm.md`
- Reference plugin layout:
  `/Users/benbowler/.claude/plugins/marketplaces/every-marketplace/plugins/compound-engineering/.claude-plugin/plugin.json`
- Reference slash command:
  `/Users/benbowler/.claude/plugins/marketplaces/every-marketplace/plugins/compound-engineering/commands/workflows/brainstorm.md:1-21`
- Helper-script invocation pattern (skill example):
  `/Users/benbowler/.claude/plugins/marketplaces/every-marketplace/plugins/compound-engineering/skills/git-worktree/SKILL.md:29-35`
- Marketplace manifest:
  `/Users/benbowler/.claude/plugins/marketplaces/every-marketplace/.claude-plugin/marketplace.json:11-36`
- Reference CLAUDE.md (triple-update rule):
  `/Users/benbowler/.claude/plugins/marketplaces/every-marketplace/plugins/compound-engineering/CLAUDE.md`

### External References

- Claude Code plugins: https://docs.claude.com/en/docs/claude-code/plugins
- Slash commands: https://docs.claude.com/en/docs/claude-code/slash-commands
- Plugin marketplaces: https://docs.claude.com/en/docs/claude-code/plugin-marketplaces
- OpenAI TTS: https://platform.openai.com/docs/guides/text-to-speech ;
  API ref: https://platform.openai.com/docs/api-reference/audio/createSpeech
- ElevenLabs TTS:
  https://elevenlabs.io/docs/api-reference/text-to-speech/convert ;
  voices: https://elevenlabs.io/docs/api-reference/voices/get-all
- ffmpeg concat demuxer: https://trac.ffmpeg.org/wiki/Concatenate
- macOS `say` / `afconvert` / `afplay` man pages (local).
- Python 3.11 `tomllib`: https://docs.python.org/3/library/tomllib.html
- `concurrent.futures.ThreadPoolExecutor`:
  https://docs.python.org/3/library/concurrent.futures.html

### Related Work

- `/compound-engineering:workflows:plan` — produces the plan files this
  plugin consumes.
- `/compound-engineering:workflows:brainstorm` — fallback input source.
- `/compound-engineering:workflows:compound` — populates
  `docs/solutions/` as we ship.

### AI-Era Considerations

- This plan was produced via `/compound-engineering:workflows:brainstorm`
  → `/compound-engineering:workflows:plan` → `/compound-engineering:deepen-plan`
  with parallel research agents (repo-research-analyst,
  learnings-researcher, best-practices-researcher,
  framework-docs-researcher, spec-flow-analyzer) and parallel review
  agents (kieran-python-reviewer, security-sentinel,
  code-simplicity-reviewer, architecture-strategist, performance-oracle,
  agent-native-reviewer, pattern-recognition-specialist,
  claude-code-guide).
- TTS provider docs and pricing change frequently — `PROVIDER_RATES` and
  voice catalogs in the helper carry a `last_verified` ISO date and
  should be re-checked each release.
- The helper deliberately stays small enough to be read end-to-end by a
  human in a single sitting; resist adding a provider abstraction layer
  with > 2 implementations before there's a fourth concrete provider.

---

## Decisions From the Deepen Pass

Explicit log of "considered and deferred" / "considered and rejected" so
future readers don't re-litigate.

### Deferred to v0.2 (not in v0.1.0)

| Item | Why deferred |
|---|---|
| **macOS Keychain integration** | One subprocess call's worth of code, but adds branch in auth path; env + config covers personal-use perfectly. |
| **Lockfile for concurrent runs** | Theoretical concern; add when a real user hits it. |
| **`--from-script` flag** | No users yet — nobody has scripts to re-render. |
| **`--voices` subcommand** | Wizard shows 5 curated voices; that's enough at v0.1. |
| **`--list-secrets` dry-run** | Useful but not blocker — `--allow-secrets` covers the escape hatch. |
| **Per-pattern secret allow (`--allow-secret=stripe`)** | Broad `--allow-secrets` is sufficient until per-pattern is requested. |
| **Voice-preview step in wizard** | Adds API round-trip; user hears the voice in the real pitch 5s later. |
| **`<pause:Xs>` cue + provider translation** | Periods and paragraph breaks pace TTS well; add only on real pacing complaints. |
| **`provider_hint` / `voice_hint` in script frontmatter** | Covert override channel into config-managed state; provider/voice belong in config + flags. |
| **Config schema version field (`schema = 1`)** | Adds zero value before a v2 exists; write the migration when one does. |
| **`write-script` agent-driver entrypoint** | Slash command is the only writer for v0.1; reachable from agents by running Claude Code or wrapping the CLI. |
| **First-party MCP server** | `--non-interactive` + `--json` + env-bootstrap let external MCP agents wrap the CLI in ~30 lines; ship MCP once CLI shape is proven. |
| **Two-voice podcast mode** | Doubles TTS cost for marginal comprehension gain over good narration. |
| **Streaming TTS playback** | Batch-then-play is fine for clips ≤ 8 min. |
| **`--watch` mode** | Useful but not load-bearing. |
| **Chapter markers in deep MP3s** | Nice but adds ffmpeg metadata complexity. |
| **Per-section navigation flags (`--skip-to risks`)** | Premature; deep playback in a player works fine. |

### Rejected (won't do in this design)

| Item | Why rejected |
|---|---|
| **Provider ABC class hierarchy** | Three functions sharing a signature in a dispatch dict is honest; an ABC with three subclasses is premature abstraction. Revisit at provider #4. |
| **Plan resolution in the helper** | Duplicates Claude-side logic; creates a drift-prone seam. Helper takes only absolute paths. |
| **`kitchen-sink preflight` subcommand** | Was originally 5 responsibilities; split into `doctor` (read-only validation) and `init`/`reconfigure` (wizard). |
| **Scalar `max_cost_usd` config** | Calibrated for one provider; per-provider table avoids interrupting every ElevenLabs run. |
| **CLI args for API keys (`--api-key`)** | Visible in `ps auxe`. Env or wizard only. |
| **Pure-markdown command (no helper)** | TTS plumbing would be re-derived every run; expensive in tokens and non-deterministic. |
| **Standalone CLI calling Claude API itself** | Duplicates what Claude Code provides; loses in-context advantage. The agent-native concern is addressed by `--non-interactive` + `--json` + env-bootstrap on the existing helper. |
| **Five-pattern-only secret scan** | Missed 2026's most common token formats (Anthropic, GitHub PAT, Stripe, Slack, Google, JWT). Expanded set + entropy fallback is cheap regex constants. |
| **Decorators for retry policy** | Hide retry from the call site, which is where cost is reasoned about. Use a plain `with_retries(fn)` helper. |
| **`allow_cloud_for_sensitive` config flag** | Was dead config in the original draft. Replaced with per-plan consent re-prompt on script-hash change. |

### Kept against simplicity pressure (with reasoning)

| Item | Why kept |
|---|---|
| **Per-chunk cache** `.pitches/.cache/<slug>-<variant>/chunk-NN.<ext>` | ~5ms disk write protects up to $0.50 of ElevenLabs spend per failed deep synth. Architecture + performance reviewers both validated. |
| **Idempotency hash with `api_key_fingerprint`** | Prevents cross-user cache reuse on shared machines; trivial to compute. |
| **Audit log** | Cheap append to a 0600 file; gives users a paper trail of what left their machine. Required for trust. |
| **Per-plan consent re-prompt on hash change** | Aligns consent with the actual data flow (script changed → re-confirm) instead of a once-per-machine privacy dialog that gets clicked through. |
| **Exit code hierarchy 1–7** | Stable contract for the slash command and external agents; replacing this with a single `sys.exit(1)` everywhere makes scripting brittle. |
| **`with_retries` helper** | Provider failures are common enough that 3-attempt jittered backoff is table stakes; the cost is one ~15-line helper. |
| **Concurrent chunk synthesis** | ~30 LOC, ~60% wall-clock reduction on deep pitches. The biggest user-visible improvement available. |
| **Per-provider cost ceilings** | Without this, ElevenLabs users get interrupted every single run and the guardrail becomes noise — defeating safety. |
| **`getpass.getpass()` for key entry** | One stdlib import; eliminates the single most common API-key leak path (shell history). |
| **Subprocess env scrub** | A 2-line dict comprehension; eliminates the second most common leak path (env inheritance to ffmpeg/afplay). |
