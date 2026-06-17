---
title: Pitch Me — audio plan walkthroughs for Claude Code
topic: pitch-me-plugin
date: 2026-05-22
status: ready-to-plan
---

# Pitch Me — audio plan walkthroughs for Claude Code

## What We're Building

A Claude Code plugin that turns a plan markdown file into two narrated audio
"pitches" so the user can digest complex plans by listening (walks, commutes,
re-grokking after a break) instead of re-reading.

User flow:

```
/pitch-me                          → newest plan in docs/plans/, or
/pitch-me docs/plans/foo.md        → explicit path, or
/pitch-me "user auth"              → fuzzy match against recent plans
```

Output: two MP3 files per plan, written to `.pitches/<plan-slug>-short.mp3`
and `.pitches/<plan-slug>-deep.mp3`.

- **Short** (~60s elevator pitch): problem, approach, key risks, success
  criteria. Auto-plays immediately so the user gets instant value.
- **Deep** (~3–8min walkthrough): overview → approach → phases → risks →
  open questions. Saved to disk for replay on the user's preferred device.

Targets plans from `/compound-engineering:workflows:plan` first, but works on
any markdown file structured as a plan (or close to it).

## Why This Approach

**Shape: slash command + small helper script (Approach B).**

The slash command (`commands/pitch-me.md`) instructs Claude to read the plan
and write two pitch scripts — this is the part only Claude can do well, because
it has the plan and surrounding repo in context. A tiny helper
(`scripts/tts.sh` or `scripts/pitch_me.py`) handles deterministic plumbing:
TTS provider dispatch, HTTP to OpenAI / ElevenLabs, fallback to macOS `say`,
file naming, `afplay` playback, first-run config wizard.

Trade-off accepted: two artifacts to maintain, but each plays to its strength.
A pure-markdown approach would force Claude to re-derive TTS plumbing every
run (expensive, non-deterministic). A standalone CLI would duplicate Claude's
script-writing for no real reuse benefit.

This mirrors the compound-engineering pattern (markdown command + occasional
script) so it composes cleanly with `/workflows:plan` → `/pitch-me`.

## Key Decisions

- **Pitch format:** Layered output — short (60s) + deep (3–8min). Both are
  generated every run; user picks which to replay later.
- **TTS providers supported:** OpenAI TTS, ElevenLabs, macOS `say`. First-run
  interactive wizard picks one, writes choice to plugin config. Override per
  call with `--provider` / `--voice` flags.
- **Plan resolution:** Arg-if-given, else newest `docs/plans/*.md`. Fuzzy
  match on plan title when arg doesn't look like a path.
- **Playback:** Auto-play the short pitch via `afplay` (macOS). Deep pitch is
  saved silently — surfaced as a file path in the response so the user can
  AirDrop to phone, sync to AirPods, etc.
- **Output location:** `.pitches/<plan-slug>-{short,deep}.mp3` at repo root,
  gitignored by default.
- **Plugin name & command:** `pitch-me` plugin, single `/pitch-me` slash
  command. Naming matches the repo (`claude-code-pitch-me-plugin`).

## Open Questions

These can be resolved during `/workflows:plan`, not blockers for brainstorm:

1. **Helper script language** — bash vs python. Bash is zero-install but
   ElevenLabs JSON handling is painful; python is cleaner but assumes
   `python3` on PATH. Lean python.
2. **First-run wizard UX** — runs inside the slash command (Claude prompts
   via `AskUserQuestion`) or in the helper script (TTY prompt)? Claude side
   is friendlier for Claude Code users but couples config to the LLM turn.
3. **API key discovery** — env vars (`OPENAI_API_KEY`, `ELEVENLABS_API_KEY`)
   only, or also support a plugin-local `.env`? Env vars are standard; local
   `.env` risks accidental commits.
4. **Pitch script caching** — should the markdown pitch scripts be saved
   alongside the MP3s (`.pitches/<plan-slug>-short.md`) so users can edit
   and re-synthesize without regenerating the script? Probably yes — cheap
   and useful.
5. **Cost guardrail** — should the command estimate chars/cost before
   calling a paid TTS API and confirm with the user above some threshold?
   Probably yes for ElevenLabs, no for OpenAI (cheap enough).
6. **Non-macOS support** — `afplay` and `say` are macOS-only. Worth
   shimming to `mpg123` / `mpv` for Linux now, or punt to v2?
7. **Brainstorm/plan dual support** — `/pitch-me` also accepts brainstorm
   docs from `docs/brainstorms/`? Same shape, useful symmetry.

## Out of Scope (YAGNI)

- Two-voice "podcast" mode (host + skeptic) — possible later; adds TTS cost
  and dialogue-script complexity for marginal comprehension gain over a
  well-written narration.
- Video / animation output.
- Streaming TTS — batch-generate-then-play is simpler and totally fine for
  60s–8min clips.
- Per-section navigation (chapter markers). Nice but not needed for v1.
- Cloud-hosted pitch library / sharing.

## Success Criteria

- Running `/pitch-me` on a fresh plan produces a playable `<slug>-short.mp3`
  within ~20s using OpenAI TTS.
- A new user can go from `git clone` to first audio playing in under 2
  minutes (assuming they have one API key).
- Switching providers means editing one config line; switching voices means
  one flag.
- Re-running on the same plan is idempotent (overwrites in place).
