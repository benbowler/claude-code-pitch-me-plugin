# AGENTS.md — `pitch-me` CLI contract

This file advertises the `pitch-me` CLI to non-Claude-Code agents (Codex,
external automation, MCP wrappers). It documents the public surface so an
agent can drive the tool without reading the source.

> **Audience:** other agents, including Codex (which reads `AGENTS.md`
> from cwd by default). For human users, see `README.md`.

## What it does

Turn a plan markdown file into two narrated audio pitches — a 60-second
elevator and a 3–8 minute deep walkthrough — via TTS.

## Install

```bash
pipx install git+https://github.com/benbowler/agent-pitch-me
```

After install, `pitch-me` is on `PATH`.

## Invocation contract

Every subcommand supports `--json` (single-line JSON output) and
`--non-interactive` (fail instead of prompting). Combine these for
headless / agent use:

```bash
PITCH_ME_NON_INTERACTIVE=1 \
PITCH_ME_PROVIDER=openai \
PITCH_ME_VOICE=nova \
OPENAI_API_KEY=sk-... \
pitch-me synth --plan "$(pwd)/docs/plans/foo.md" --variant short --json
```

## Subcommands

| Subcommand | Purpose | Required args | Optional flags |
|---|---|---|---|
| `doctor` | Read-only environment check. Exits 0 healthy, 7 if a dependency is missing. | — | `--json` |
| `init` *(alias `reconfigure`)* | Interactive first-run wizard. Writes `~/.config/pitch-me/config.toml`. **Refuses in `--non-interactive` mode** (exit 2). | — | — |
| `synth` | Synthesize an audio pitch from an existing pitch script at `.pitches/<slug>-<variant>.md`. | `--plan <abs>`, `--variant {short,deep}` | `--force`, `--allow-secrets`, `--json` |
| `play` | Play a previously synthesized pitch. | `--plan <abs>`, `--variant {short,deep}` | `--no-play`, `--json` |

**Important:** `synth` does **not** write the pitch script. The script
must already exist at `.pitches/<slug>-<variant>.md`. The slash command
generates these; external agents must write them themselves before
calling `synth`. (A `write-script` subcommand that drives an LLM directly
is deferred to v0.2.)

## Global flags

| Flag | Effect |
|---|---|
| `--json` | Emit a single JSON line on stdout and exit. |
| `--non-interactive` | Never prompt. Fail with structured error if a prompt would be required. Also enabled by `PITCH_ME_NON_INTERACTIVE=1`. |
| `-v`, `--verbose` | Bump logging to DEBUG on stderr. |

## Exit codes (stable contract)

| Code | Exception | Meaning |
|---|---|---|
| 0 | — | Success |
| 1 | `PitchMeError` | Generic / uncategorized |
| 2 | `ConfigError` | Missing or invalid config; run `pitch-me reconfigure` |
| 3 | `PlanNotFoundError` | `--plan` path doesn't exist or pitch script missing |
| 4 | `ProviderError` | TTS API returned an error (auth, rate-limit, server) |
| 5 | `SecretDetectedError` | Pitch script contained likely secrets |
| 6 | `CostCeilingError` | Estimated cost over `max_cost_usd[<provider>]` |
| 7 | `DependencyMissingError` | Python ≥ 3.11 / ffmpeg / audio player missing |

These are part of the public contract. Scripts and agents can switch on
them.

## Environment variables

| Variable | Purpose |
|---|---|
| `OPENAI_API_KEY` | OpenAI TTS auth |
| `ELEVENLABS_API_KEY` | ElevenLabs auth |
| `PITCH_ME_PROVIDER` | `openai` / `elevenlabs` / `say` — bootstrap without wizard |
| `PITCH_ME_VOICE` | Provider-specific voice name or ID |
| `PITCH_ME_MODEL` | Override the model for the configured provider |
| `PITCH_ME_NON_INTERACTIVE` | `1` → fail instead of prompting |
| `PITCH_ME_NO_PLAY` | `1` → never invoke the audio player; just write files |
| `PITCH_ME_MAX_COST_OPENAI` | Per-call cost ceiling for OpenAI ($) |
| `PITCH_ME_MAX_COST_ELEVENLABS` | Per-call cost ceiling for ElevenLabs ($) |
| `PITCH_ME_CONFIG` | Override config file path (default `~/.config/pitch-me/config.toml`) |
| `PITCH_ME_LOG_LEVEL` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |

## JSON output shape

`doctor --json`:

```json
{
  "ok": true,
  "python_version": "3.12.1",
  "ffmpeg": "/opt/homebrew/bin/ffmpeg",
  "player": "afplay",
  "config": "ready",
  "pitches_dir": "ready",
  "gitignore_entry": "present",
  "platform": "darwin"
}
```

`synth --json`:

```json
{
  "ok": true,
  "path": "/abs/path/.pitches/foo-short.mp3",
  "variant": "short",
  "provider": "openai",
  "model": "gpt-4o-mini-tts",
  "voice": "nova",
  "chunks": 1,
  "bytes": 27548,
  "duration_sec": 47.2,
  "cost_usd": 0.014,
  "cached": false,
  "script_sha256": "ab12..."
}
```

`play --json`:

```json
{
  "ok": true,
  "path": "/abs/path/.pitches/foo-short.mp3",
  "variant": "short",
  "played": true,
  "player": "afplay"
}
```

Any subcommand on error:

```json
{
  "ok": false,
  "error": "ProviderError",
  "exit_code": 4,
  "message": "OpenAI returned 401: invalid_api_key (truncated)",
  "hint": "run `pitch-me reconfigure` or set OPENAI_API_KEY"
}
```

## Side effects

- Reads `~/.config/pitch-me/config.toml` (mode `0600`).
- Appends to `~/.config/pitch-me/audit.log` on each cloud TTS call.
- Reads/writes the cwd's `.pitches/` directory (mode `0700`).
- May modify the cwd's `.gitignore` (with consent) on first run.
- Spawns subprocesses: `ffmpeg`, `afplay`/`mpv`/`mpg123`/`ffplay`/`paplay`,
  `say` (macOS only), `afconvert` (macOS only).

## Security

- API keys never appear in CLI args, `ps` output, shell history, error
  logs, or child-process env.
- `Authorization:` / `xi-api-key:` headers are redacted from all logged
  bodies.
- Pitch scripts are scanned for ~14 well-known secret patterns + a
  Shannon-entropy fallback; cloud TTS refuses to send a script that
  matches (override with `--allow-secrets`).
- `say` provider is local-only and is exempt from the scan.
- Each cloud call is recorded in `~/.config/pitch-me/audit.log`
  (timestamp, provider, model, voice, plan path, byte count, cost,
  script SHA-256 — never the script body).

## Status

v0.1.0 — `doctor` and `init` fully implemented. `synth` and `play` are
Phase 2 work (the helper currently raises `NotImplementedError` for
those subcommands). See
[`docs/plans/2026-05-22-feat-pitch-me-plugin-plan.md`](docs/plans/2026-05-22-feat-pitch-me-plugin-plan.md)
for the full plan and Phase 2 deliverables.
