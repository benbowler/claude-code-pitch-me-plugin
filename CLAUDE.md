# CLAUDE.md — plugin conventions for `pitch-me`

Read this before editing the plugin. Terse on purpose.

## Architecture in one paragraph

Two-process split. The slash command at `commands/pitch-me.md` drives
Claude to write pitch scripts (the creative work). The Python package at
`pitch_me/__init__.py` (single readable file) handles deterministic
plumbing — TTS HTTP, chunking, ffmpeg concat, playback, config, audit
log, secret scan. Claude never makes a TTS call directly; the helper
never resolves a plan path or asks the user a question.

## Invocation pattern

The slash command invokes the helper as:

```bash
PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me <subcommand> [flags]
```

`${CLAUDE_PLUGIN_ROOT}` is the canonical Claude-Code-provided env var for
the plugin's install directory. Never use relative paths — the cwd at
command time is the user's project, not the plugin.

When the helper is `pipx install`ed independently (for Codex / CI), it's
on `PATH` as `pitch-me` and the env var is not needed. Both invocation
paths run the same code.

## Triple-update rule

Whenever you change behavior, touch three files together in the same
commit:

1. `pitch_me/__init__.py` — the implementation
2. `CHANGELOG.md` — under `## [Unreleased]`
3. `README.md` — if user-facing behavior changes

Bump `version` in `.claude-plugin/plugin.json` and `pyproject.toml`
together when releasing. They are the same version, always.

## Security guards (never relax these)

These are not style preferences; they are blockers for any PR:

- API keys must be read via `getpass.getpass()` in the wizard. Never
  `input()`, never CLI args, never echoed.
- All subprocess calls (ffmpeg, afplay, afconvert, say) spawn with
  `*_API_KEY` scrubbed from env: `{k: v for k, v in os.environ.items()
  if not k.endswith("_API_KEY")}`.
- `Authorization:` and `xi-api-key:` headers are redacted from every
  logged response or error message. Server response bodies are truncated
  to 500 chars before being surfaced.
- Config file writes use `O_NOFOLLOW`, `chmod 0o600` *before* `os.replace`,
  and verify the parent dir isn't a symlink and is owned by `os.geteuid()`.
- `.pitches/` is created with mode `0700`. The audio is the plan in
  another form; never world-readable.
- The pitch script (not the raw plan) is scanned for ~14 secret patterns
  + Shannon-entropy fallback before any cloud TTS call.

## Python style (from the deepen pass)

- Single-file `pitch_me/__init__.py` until a third TTS provider lands.
- Stdlib only — no `pip install` needed at runtime.
- Python ≥ 3.11. `from __future__ import annotations` at top of file.
- Type hints everywhere (`list[str]`, `dict[str, Any]`, `str | None`).
- Exception hierarchy with stable exit codes 1–7. `sys.exit` only in
  `main()`; everything else raises.
- `argparse` with subparsers — no `click`, no `typer`.
- Provider implementations are plain functions, not an ABC. Dispatch via
  `PROVIDERS: dict[str, Callable]`.
- `with_retries(fn, ...)` helper for retry policy. **Not a decorator**:
  retries belong visible at the call site where cost is reasoned about.
- `atomic_write_bytes(path, data)` for every disk write. Tempfile next to
  target, `os.replace`.
- `subprocess.run([...], check=True, capture_output=True, text=True)`
  with a list argv. Never `shell=True`. Never `os.system`.

## File-on-disk layout

```
.claude-plugin/
  plugin.json          # plugin manifest — fields ordered per ref
  marketplace.json     # self-marketplace — single-repo pattern
commands/
  pitch-me.md          # the slash command (the "writer")
pitch_me/
  __init__.py          # the helper (the "plumber") — single readable file
tests/
  test_pitch_me.py     # stdlib unittest only, network-free
examples/
  sample-plan.md       # used in README walkthrough
docs/
  brainstorms/
  plans/
  solutions/           # populated via /workflows:compound as we ship
AGENTS.md              # CLI contract for non-Claude-Code agents (Codex)
pyproject.toml         # pipx install + [project.scripts] entry point
.gitignore             # includes .pitches/
LICENSE                # MIT
CHANGELOG.md           # Keep a Changelog
README.md
CLAUDE.md              # this file
```

## When in doubt

The source of truth for v0.1.0 is
[`docs/plans/2026-05-22-feat-pitch-me-plugin-plan.md`](docs/plans/2026-05-22-feat-pitch-me-plugin-plan.md).
It captures every design decision, the reviewer trade-offs, and the
considered-but-deferred list. Read it before changing architecture; if a
proposed change contradicts the plan, update the plan first (or note an
explicit deviation in the commit).
