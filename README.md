# agent-pitch-me

Turn a plan markdown file into two narrated audio "pitches" — a 60-second
elevator and a 3–8 minute deep walkthrough — so you can digest complex
plans by listening on a walk, in transit, or between meetings.

```
/pitch-me                          # Claude Code: newest plan in docs/plans/
/pitch-me docs/plans/foo.md        # explicit path
/pitch-me "user auth"              # fuzzy match against plan titles

pitch-me synth --plan ./foo.md \   # Codex / CLI / CI / cron
  --variant short --json
```

## Status

**v0.1.0 — Phase 1 (foundation) in progress.** The slash command,
plugin/marketplace manifests, `pitch_me/__init__.py` skeleton with
`doctor` + `init`, and the test suite are landed. `synth` and `play` are
Phase 2.

Source of truth for the whole design:
[`docs/plans/2026-05-22-feat-pitch-me-plugin-plan.md`](docs/plans/2026-05-22-feat-pitch-me-plugin-plan.md).

## Why

Plans written by `/workflows:plan` are dense — designed to be referenced,
not absorbed on first read. Going for a walk and *listening* to a tight
pitch loads the context into your head in a way reading doesn't.
`pitch-me` collapses copy-paste-into-TTS-tool-pick-voice-handle-chunking
into a single command.

## Install

### Path 1 — Claude Code (slash command)

```
/plugin marketplace add github:benbowler/agent-pitch-me
/plugin install pitch-me
```

Then run `/pitch-me` in any Claude Code session. On first invocation the
helper runs a one-time wizard to pick your TTS provider and store the key.

### Path 2 — Standalone CLI (Codex, CI, cron, scripts)

```bash
pipx install git+https://github.com/benbowler/agent-pitch-me
pitch-me doctor --json
```

Works identically — same Python code under the hood. Useful when you want
the pipeline outside Claude Code, e.g. inside a Codex agent loop or a CI
step that narrates the latest PR description.

### Path 3 — MCP server *(v0.2)*

Once v0.1 ships and the CLI shape is proven, a thin MCP wrapper will
expose `synthesize_pitch(plan_path, variant) → audio_path` to any
MCP-capable agent. The `--json` + `--non-interactive` foundation already
present makes this a ~30-line follow-up.

## What it costs

Typical short + deep pitch (~7,400 chars total) on default settings:

- **OpenAI `gpt-4o-mini-tts`:** ~$0.11 per pitch.
- **ElevenLabs `eleven_multilingual_v2` (Creator):** ~$2.20 per pitch.
- **macOS `say`:** free, offline.

Per-provider cost ceilings (`max_cost_usd.openai = 0.25`,
`max_cost_usd.elevenlabs = 3.00`) prompt you to confirm above the
threshold. See the [plan's "Cost guardrail" section](docs/plans/2026-05-22-feat-pitch-me-plugin-plan.md)
for the full table.

## Privacy

- `say` provider is local-only — nothing leaves the machine.
- OpenAI and ElevenLabs receive **only the pitch script** (Claude's
  narration), never the raw plan.
- Every cloud call is recorded in `~/.config/pitch-me/audit.log`
  (timestamp, provider, model, plan path, byte count, cost, script
  SHA-256 — never the body).
- Each pitch script is scanned for ~14 well-known secret patterns +
  Shannon-entropy fallback before any cloud TTS call; refused unless
  you pass `--allow-secrets`.

## Requirements

- Python ≥ 3.11
- `ffmpeg` on `PATH` (for OpenAI / ElevenLabs MP3 output)
- An audio player: `afplay` (macOS built-in), `mpv`, `mpg123`, `ffplay`,
  or `paplay`
- API key for OpenAI or ElevenLabs (not needed for `say`)

`pitch-me doctor` reports which of these are missing and how to fix them.

## License

[MIT](LICENSE) — © 2026 Ben Bowler.
