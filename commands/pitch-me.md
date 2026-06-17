---
name: pitch-me
description: Generate a narrated audio pitch from a plan markdown file
argument-hint: "[plan path or fuzzy name; empty = newest in docs/plans/]"
---

# Pitch Me — narrated audio walkthroughs for your plans

**Note: The current year is 2026.** Use this when dating output files and
searching for documentation.

Turn a plan markdown file into two narrated audio pitches — a 60-second
elevator and a 3–8 minute deep walkthrough — so the user can digest a
complex plan by listening (walks, transit, between meetings) instead of
re-reading. The short pitch auto-plays; the deep one is saved to disk.

## Plan Input

<plan_input> #$ARGUMENTS </plan_input>

**If the input above is empty:** resolve the newest plan in
`docs/plans/*.md`, fallback to newest `docs/brainstorms/*.md`. If neither
directory exists, tell the user:
"No plans found. Pass an explicit path: `/pitch-me docs/plans/foo.md`".

## Main Tasks

### 1. Resolve the Plan

<thinking>
Plan resolution lives entirely in the slash command, not the Python
helper. The helper accepts only `--plan <absolute-path>`. Fuzzy matching,
AskUserQuestion disambiguation, newest-by-mtime — all LLM-natural tasks I
should do here.
</thinking>

Apply this resolution order to `$ARGUMENTS`:

- **Empty** → list `docs/plans/*.md` sorted by mtime descending, pick the
  newest. If none, fall back to `docs/brainstorms/*.md`. If neither
  exists, error with the message above.
- **Contains `/` or ends `.md`** → treat as a literal path. If missing,
  error: "plan not found: `<path>`".
- **Bare token** → fuzzy match against `docs/plans/*.md` (filename and
  YAML frontmatter `title:`, case-insensitive substring):
  - 0 matches → print the 3 newest plans as suggestions, exit.
  - 1 match → use it.
  - More than 1 match → use **AskUserQuestion** with a numbered list to
    disambiguate.

Resolve to an **absolute path** and a **slug** (the filename without
`.md`, kebab-cased). These two values flow through to every helper call.

### 2. Doctor — verify environment

Run:

```bash
PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me doctor --json
```

Parse the JSON output. Expected fields: `python_version`, `ffmpeg`,
`player`, `config`, `pitches_dir`, `gitignore_entry`. If `config` is
`missing`, run the wizard:

```bash
PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me init
```

If any other check fails (no Python ≥ 3.11, no `ffmpeg`, no audio
player), surface the doctor's `hint` field to the user and stop —
synthesis will fail without these.

### 3. Write Pitch Scripts

<thinking>
The pitch script is the **only thing that hits TTS** — the raw plan
(with code fences, mermaid diagrams, file:line refs) never does. I need
to produce two markdown files with strict frontmatter that the helper
validates against an allow-list of keys.
</thinking>

Read the plan file. Produce two markdown files, both following this
**exact** frontmatter schema (the helper rejects unknown keys):

**`.pitches/<slug>-short.md`:**

```markdown
---
schema: 1
slug: <slug>
variant: short
plan: <relative-path-to-plan>
target_seconds: 60
target_words: 150
---

# Short pitch — <Title from plan frontmatter>

<150-ish words. Plain English. Numbers spelled out. No code, no file
paths, no markdown syntax, no mermaid, no URLs. Structure:
hook → problem → approach → 1 key risk → 1 success criterion.>
```

**`.pitches/<slug>-deep.md`** (same shape, with `variant: deep`,
`target_seconds: 360`, `target_words: 900`, and a body of 600–1200 words
broken into paragraphs: *Overview* → *Why this matters* → *The approach*
→ *Phases* → *Risks* → *Open questions*).

**Narration discipline:**
- Describe diagrams in prose; don't read mermaid syntax.
- Drop file:line citations from the narration.
- If the plan lists no explicit risks, say "no explicit risks listed"
  rather than fabricate.
- Use natural pauses via periods and paragraph breaks; no `<pause>` tags.

### 4. Synthesize — short first (background), then deep

For latency, the short pitch synthesizes in the background while the
deep script is being written. Use this exact sequence in Bash blocks so
the user hears short audio fastest:

```bash
# Short begins synthesizing in background:
PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me synth \
  --plan "<absolute-plan-path>" --variant short --json &
SHORT_PID=$!

# (while that runs, you write the deep script above)

# Then deep synthesis in background:
PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me synth \
  --plan "<absolute-plan-path>" --variant deep --json &
DEEP_PID=$!

# Wait for short before playing:
wait $SHORT_PID
```

### 5. Play the Short Pitch

```bash
PYTHONPATH=${CLAUDE_PLUGIN_ROOT} python3 -m pitch_me play \
  --plan "<absolute-plan-path>" --variant short
```

Print the deep MP3 path so the user can replay later:

```
Deep pitch ready: .pitches/<slug>-deep.mp3
```

### 6. Post-Generation Options

Use **AskUserQuestion** with these options:

1. **Play deep pitch now** — invoke `play --variant deep`.
2. **Open the pitch script in editor** — `open .pitches/<slug>-deep.md`.
3. **Regenerate with a different voice** — re-run with `--voice <name>`,
   offering 3 alternatives from the configured provider's curated list.
4. **Switch provider** — invoke `reconfigure`.
5. **Done** — exit.

(The "Other" option is provided automatically by the tool for free-text
follow-up.)

## Error Handling

If any helper call exits non-zero, surface the JSON `error` field and
the suggested `hint` to the user. Exit codes are stable:

| Code | Meaning |
|---|---|
| 1 | Generic `PitchMeError` |
| 2 | `ConfigError` — missing/invalid config; run `reconfigure` |
| 3 | `PlanNotFoundError` — the plan path doesn't exist |
| 4 | `ProviderError` — TTS API failure (auth, network, server) |
| 5 | `SecretDetectedError` — script contained likely secrets |
| 6 | `CostCeilingError` — over the per-provider `max_cost_usd` |
| 7 | `DependencyMissingError` — Python / ffmpeg / player missing |

For exit 5 (secrets detected): tell the user which pattern matched (the
JSON includes `pattern_name` — **never echo the secret itself**).

## Privacy

- `say` provider is local-only — nothing leaves the machine.
- OpenAI and ElevenLabs receive the **pitch script** (Claude's narration),
  never the raw plan.
- The helper appends each cloud call to `~/.config/pitch-me/audit.log`
  with timestamp, provider, model, voice, plan path, byte count, cost,
  and the script's SHA-256 (never the body).

**NEVER send raw plan text to TTS — only the rewritten pitch scripts.**
