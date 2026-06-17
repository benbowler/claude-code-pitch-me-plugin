# Changelog

All notable changes to `pitch-me` are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- Install instructions: `/plugin marketplace add` takes `owner/repo`, not
  `github:owner/repo`. Updated README, plan, and plugin manifest's
  `repository` field (now full HTTPS URL).

### Added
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
