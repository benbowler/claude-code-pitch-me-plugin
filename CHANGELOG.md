# Changelog

All notable changes to `pitch-me` are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added (Phase 2 — core synthesis)
- `http_post_json` helper with TLS via `ssl.create_default_context()`,
  redaction of auth headers in error messages, 500-char body truncation.
- `with_retries(fn, ...)` plain function (not a decorator) with jittered
  exponential backoff (1s/4s/15s × random(0.7, 1.3)); retries on
  `TransientProviderError` (429/5xx), fails fast on auth errors.
- **OpenAI provider** (`synth_openai`): `POST /v1/audio/speech` with
  `gpt-4o-mini-tts` + `instructions`, response_format=mp3.
- **ElevenLabs provider** (`synth_elevenlabs`): voice name → ID
  resolution from a curated cache (Rachel / Bella / Adam / Antoni / Domi
  plus raw 20-char IDs accepted), `eleven_multilingual_v2`,
  output_format `mp3_44100_128`.
- **macOS `say` provider** (`synth_say`): subprocess + AIFF → M4A via
  `afconvert -f m4af -d aac`. No chunking needed (no realistic char cap).
- **Concurrent chunk synthesis** via `concurrent.futures.ThreadPoolExecutor`
  (4 workers OpenAI / 2 ElevenLabs / 1 say). Chunk order preserved on
  concat.
- **`ffmpeg_concat`** with atomic rename; subprocess env scrubbed of
  `*_API_KEY` so ffmpeg never sees credentials.
- **Per-chunk cache** at `.pitches/.cache/<slug>-<variant>/chunk-NN-<hash>.<ext>`.
  Cache key is content + provider + voice + model. A 429 mid-deep
  doesn't waste already-paid-for chunks; re-run picks up from the next
  unsynthesized chunk.
- **Output cache** via `.<output>.meta.json` sidecar (script SHA-256 +
  byte count + cost + duration). Re-running on an unchanged script
  returns the cached file with `cached: true`. `--force` invalidates.
- **Per-plan consent re-prompt** stored in
  `~/.config/pitch-me/consent.toml`. Prompts when (plan, script hash)
  pair is new; `PITCH_ME_AUTO_CONSENT=1` suppresses; `say` exempt.
- **Per-provider cost guardrail**: estimates from `len(body) ×
  PROVIDER_RATES[provider, model]` before sending. Prompts above ceiling
  interactively; raises `CostCeilingError` (exit 6) in
  `--non-interactive`.
- **Audit log**: appends one line per cloud TTS call to
  `~/.config/pitch-me/audit.log` (timestamp, provider, model, voice,
  plan, chunks, bytes, cost, script SHA-256 — never the body).
- **`parse_pitch_script`**: strict allow-list of frontmatter keys
  (`schema`, `slug`, `variant`, `plan`, `target_seconds`,
  `target_words`); unknown keys fail with line number.
- **Subprocess env scrub**: every `subprocess.run` for ffmpeg / afplay /
  afconvert / say spawns with `*_API_KEY` removed via
  `scrubbed_subprocess_env()`.
- **`cmd_synth` and `cmd_play`** fully wired through the pipeline.
- 90 tests passing (up from 66) — adds coverage for `with_retries`,
  frontmatter parsing, chunk cache paths, consent round-trip, cost
  guardrail, mocked OpenAI / ElevenLabs HTTP, end-to-end `say` synthesis
  on macOS.

### Fixed
- Install instructions: `/plugin marketplace add` takes `owner/repo`, not
  `github:owner/repo`. Updated README, plan, and plugin manifest's
  `repository` field (now full HTTPS URL).

### Added (Phase 1 — foundation)
- Project scaffolding under `agent-pitch-me` public repo.
- `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`
  (self-marketplace pattern).
- `commands/pitch-me.md` — the slash command, full prompt with plan
  resolution, doctor, script writing, background-synthesis flow, play,
  and post-generation options menu.
- `pitch_me/__init__.py` — single-file Python package: constants,
  exception hierarchy (exit codes 1–7), `Config` dataclass, pure helpers
  (`slugify`, `chunk_script`, `hash_script`, `atomic_write_bytes`,
  `scan_for_secrets`, `redact_for_log`, `estimate_cost`), IO helpers
  (config TOML round-trip, gitignore, audit log), `doctor` subcommand
  fully functional, `init`/`reconfigure` wizard with `getpass`,
  `synth`/`play` stubs raising `NotImplementedError` (Phase 2 work).
- `pyproject.toml` enabling `pipx install git+https://...` →
  `pitch-me` CLI for Codex / CI / cron use.
- `AGENTS.md` — CLI contract for non-Claude-Code agents: subcommands,
  flags, env vars, exit codes, JSON output shape, side effects, security
  notes.
- `CLAUDE.md` — plugin conventions, the `${CLAUDE_PLUGIN_ROOT}` /
  `PYTHONPATH=…` invocation pattern, triple-update rule, security guards
  that block PRs.
- `tests/test_pitch_me.py` — stdlib `unittest` covering chunking,
  hashing, secret scan (expanded patterns + entropy + escape-hatch
  comment), config TOML round-trip, exit code mapping, `doctor` JSON
  output, `--non-interactive` failure paths.
- `examples/sample-plan.md` — minimal example plan for README walkthrough.

## [0.1.0] — TBD

First tagged release. Will be cut once Phase 2 (provider synthesis +
playback) lands.
