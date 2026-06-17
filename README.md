# agent-pitch-me

Turn a plan markdown file into two narrated audio "pitches" — a 60-second
elevator and a 3–8 minute deep walkthrough — so you can digest complex
plans by listening on a walk, in transit, or between meetings.

## Status

**In development — v0.1.0 planning complete, implementation in progress.**

The design and architecture are fully captured in
[`docs/plans/2026-05-22-feat-pitch-me-plugin-plan.md`](docs/plans/2026-05-22-feat-pitch-me-plugin-plan.md)
(the deepened plan from `/workflows:plan` + `/deepen-plan`). The original
brainstorm lives at
[`docs/brainstorms/2026-05-22-pitch-me-plugin-brainstorm.md`](docs/brainstorms/2026-05-22-pitch-me-plugin-brainstorm.md).

## What it does (once it ships)

Run `/pitch-me` in Claude Code (or `pitch-me` as a standalone CLI from
Codex / CI / cron) on a plan markdown file. It writes two narration
scripts, synthesises them via your chosen TTS provider (OpenAI,
ElevenLabs, or macOS `say`), auto-plays the short elevator pitch, and
saves the deep walkthrough to disk for later.

## Install (planned)

**Claude Code:**

```
/plugin marketplace add github:benbowler/agent-pitch-me
/plugin install pitch-me
```

**Codex / standalone CLI:**

```bash
pipx install git+https://github.com/benbowler/agent-pitch-me
pitch-me synth --plan ./docs/plans/foo.md --variant short --json
```

Both paths share the same Python helper; see the plan's
*Distribution & Consumption* section for the full matrix.

## License

MIT — see [LICENSE](LICENSE).
