"""
pitch-me — generate narrated audio pitches from plan markdown.

This module is intentionally a single readable file, top-down. Read it in
order: constants → exceptions → dataclasses → pure helpers → IO helpers →
provider stubs → pipeline → subcommand handlers → CLI.

Architecture & rationale: see CLAUDE.md and
docs/plans/2026-05-22-feat-pitch-me-plugin-plan.md.

v0.1.0 status: `doctor` and `init`/`reconfigure` are fully implemented;
`synth` and `play` raise NotImplementedError (Phase 2 work).
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import logging
import math
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping, NoReturn

__version__ = "0.1.0"

log = logging.getLogger("pitch_me")


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CHUNK_MAX_CHARS = 3500
RETRY_DELAYS = (1.0, 4.0, 15.0)
ENTROPY_THRESHOLD = 4.5
ENTROPY_MIN_TOKEN_LEN = 32

CONFIG_PATH = Path(
    os.environ.get("PITCH_ME_CONFIG", "~/.config/pitch-me/config.toml")
).expanduser()
AUDIT_LOG_PATH = Path("~/.config/pitch-me/audit.log").expanduser()
CONSENT_PATH = Path("~/.config/pitch-me/consent.toml").expanduser()

DEFAULT_INSTRUCTIONS = "Warm, conversational, like explaining to a teammate."

# Per-provider model defaults
DEFAULT_MODELS: Mapping[str, str | None] = MappingProxyType({
    "openai": "gpt-4o-mini-tts",
    "elevenlabs": "eleven_multilingual_v2",
    "say": None,
})

# Per-provider concurrent chunk workers (deepen-pass perf finding).
PROVIDER_CONCURRENCY: Mapping[str, int] = MappingProxyType({
    "openai": 4,
    "elevenlabs": 2,
    "say": 1,
})

# Per-provider per-call cost ceiling in USD (deepen-pass: scalar would
# have interrupted every ElevenLabs run).
DEFAULT_MAX_COST: Mapping[str, float] = MappingProxyType({
    "openai": 0.25,
    "elevenlabs": 3.00,
    "say": 0.0,
})


@dataclass(frozen=True, slots=True)
class ProviderRate:
    """Provider × model billing rate. `last_verified` tracks staleness."""
    usd_per_1k_chars: float
    last_verified: str  # ISO yyyy-Qn or YYYY-MM-DD


# Rate constants — review quarterly during release prep.
PROVIDER_RATES: Mapping[tuple[str, str], ProviderRate] = MappingProxyType({
    ("openai", "gpt-4o-mini-tts"): ProviderRate(0.015, "2026-Q2"),
    ("openai", "tts-1"): ProviderRate(0.015, "2026-Q2"),
    ("openai", "tts-1-hd"): ProviderRate(0.030, "2026-Q2"),
    ("elevenlabs", "eleven_multilingual_v2"): ProviderRate(0.30, "2026-Q2"),
    ("elevenlabs", "eleven_turbo_v2_5"): ProviderRate(0.15, "2026-Q2"),
    ("elevenlabs", "eleven_flash_v2_5"): ProviderRate(0.075, "2026-Q2"),
    ("say", None): ProviderRate(0.0, "n/a"),
})

# Curated voice list shown in the wizard. (provider → [(name, description), ...])
# Five voices per provider; users pick more later via reconfigure.
WIZARD_VOICES: Mapping[str, tuple[tuple[str, str], ...]] = MappingProxyType({
    "openai": (
        ("nova",    "bright, energetic — good default"),
        ("alloy",   "neutral, professional"),
        ("onyx",    "deep, calm"),
        ("echo",    "warm, narrative"),
        ("shimmer", "soft, conversational"),
    ),
    "elevenlabs": (
        ("Rachel",  "calm, clear American female (default)"),
        ("Bella",   "warm American female"),
        ("Adam",    "deep American male"),
        ("Antoni",  "bright American male"),
        ("Domi",    "youthful American female"),
    ),
    "say": (
        ("Samantha", "macOS default female (en-US)"),
        ("Alex",     "macOS male (en-US)"),
        ("Karen",    "Australian female"),
        ("Daniel",   "British male"),
        ("Moira",    "Irish female"),
    ),
})

# ElevenLabs voice name → ID resolution (cached defaults; full list via
# /v2/voices in Phase 2).
ELEVENLABS_VOICE_IDS: Mapping[str, str] = MappingProxyType({
    "Rachel": "21m00Tcm4TlvDq8ikWAM",
    "Bella":  "EXAVITQu4vr4xnSDxMaL",
    "Adam":   "pNInz6obpgDQGcFmaJgB",
    "Antoni": "ErXwobaYiN019PkySvjV",
    "Domi":   "AZnzlk1XvdvUeBnXmlld",
})

# Secret-scan patterns. Expanded in the deepen pass beyond the original 5
# to cover 2026's common token formats.
SECRET_PATTERNS: Mapping[str, str] = MappingProxyType({
    "openai":       r"sk-[A-Za-z0-9]{20,}",
    "anthropic":    r"sk-ant-[A-Za-z0-9_\-]{40,}",
    "github_pat":   r"github_pat_[A-Za-z0-9_]{60,}",
    "github_token": r"gh[pousr]_[A-Za-z0-9]{36,}",
    "stripe_live":  r"sk_live_[A-Za-z0-9]{24,}",
    "stripe_rk":    r"rk_live_[A-Za-z0-9]{24,}",
    "stripe_whsec": r"whsec_[A-Za-z0-9]{32,}",
    "slack":        r"xox[abprs]-[A-Za-z0-9-]{10,}",
    "google":       r"AIza[0-9A-Za-z\-_]{35}",
    "google_oauth": r"1//[0-9A-Za-z\-_]{40,}",
    "jwt":          r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.",
    "aws":          r"AKIA[0-9A-Z]{16}",
    "pem":          r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "basic_auth":   r"https?://[^/\s:]+:[^/\s@]+@",
})

# Entropy-scan proximity keywords. Only flag a high-entropy token if one
# of these appears in the prior ~3 whitespace-tokens.
ENTROPY_PROXIMITY_KEYWORDS = re.compile(
    r"\b(key|secret|token|password|bearer|api|auth|credential)\b",
    re.IGNORECASE,
)

# Headers whose values must never appear in logs / error messages.
# Greedy match to end-of-line so `Authorization: Bearer <key>` redacts
# the whole secret payload, not just the first whitespace-delimited token.
REDACT_HEADER_PATTERN = re.compile(
    r"(authorization|xi-api-key|x-api-key|api-key)\s*[:=]\s*[^\r\n]*",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Exception hierarchy (stable exit codes 1–7; see AGENTS.md)
# ---------------------------------------------------------------------------


class PitchMeError(Exception):
    """Base class. All raised exceptions are mapped to an exit code."""
    exit_code: int = 1


class ConfigError(PitchMeError):
    exit_code = 2


class PlanNotFoundError(PitchMeError):
    exit_code = 3


class ProviderError(PitchMeError):
    exit_code = 4


class TransientProviderError(ProviderError):
    """Retryable provider failure (429, 5xx)."""
    exit_code = 4


class SecretDetectedError(PitchMeError):
    exit_code = 5

    def __init__(self, message: str, pattern_name: str) -> None:
        super().__init__(message)
        self.pattern_name = pattern_name


class CostCeilingError(PitchMeError):
    exit_code = 6

    def __init__(self, message: str, estimated_usd: float, ceiling_usd: float) -> None:
        super().__init__(message)
        self.estimated_usd = estimated_usd
        self.ceiling_usd = ceiling_usd


class DependencyMissingError(PitchMeError):
    exit_code = 7


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Config:
    """Effective runtime config: file values + env overrides applied."""
    provider: str
    voice: str
    model: str | None = None
    instructions: str | None = None
    max_cost_usd: Mapping[str, float] = field(
        default_factory=lambda: MappingProxyType(dict(DEFAULT_MAX_COST))
    )
    openai_api_key: str | None = None
    elevenlabs_api_key: str | None = None

    def cost_ceiling(self) -> float:
        return self.max_cost_usd.get(self.provider, 0.0)

    def needs_api_key(self) -> bool:
        return self.provider in ("openai", "elevenlabs")

    def api_key(self) -> str | None:
        if self.provider == "openai":
            return os.environ.get("OPENAI_API_KEY") or self.openai_api_key
        if self.provider == "elevenlabs":
            return os.environ.get("ELEVENLABS_API_KEY") or self.elevenlabs_api_key
        return None


@dataclass(frozen=True, slots=True)
class Chunk:
    index: int
    text: str


@dataclass(frozen=True, slots=True)
class SynthResult:
    path: Path
    variant: str
    provider: str
    model: str | None
    voice: str
    chunks: int
    bytes: int
    duration_sec: float
    cost_usd: float
    cached: bool
    script_sha256: str


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def slugify(name: str) -> str:
    """Turn a filename or title into a stable kebab-case slug."""
    name = name.lower().removesuffix(".md")
    name = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
    return name or "untitled"


def chunk_script(text: str, max_chars: int = CHUNK_MAX_CHARS) -> list[Chunk]:
    """Split text on sentence boundaries; hard-cap at max_chars as a last resort.

    Deterministic for identical input — this is load-bearing for the
    idempotency hash. Boundary regex matches `.`, `!`, `?` followed by
    whitespace.
    """
    if not text.strip():
        return []
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    chunks: list[str] = []
    buf = ""
    for s in sentences:
        if not s:
            continue
        # Sentence itself longer than the cap → hard-split it.
        if len(s) > max_chars:
            if buf:
                chunks.append(buf)
                buf = ""
            for i in range(0, len(s), max_chars):
                chunks.append(s[i:i + max_chars])
            continue
        candidate = (buf + " " + s).strip() if buf else s
        if len(candidate) <= max_chars:
            buf = candidate
        else:
            chunks.append(buf)
            buf = s
    if buf:
        chunks.append(buf)
    return [Chunk(index=i, text=t) for i, t in enumerate(chunks)]


def hash_script(
    text: str,
    provider: str,
    voice: str,
    model: str | None,
    api_key_fingerprint: str = "",
) -> str:
    """SHA-256 over the inputs that affect synthesis output.

    Includes `api_key_fingerprint` so caches don't bleed across users on
    a shared machine (security reviewer's gap).
    """
    h = hashlib.sha256()
    h.update(text.encode("utf-8"))
    h.update(b"\x00")
    h.update(provider.encode("utf-8"))
    h.update(b"\x00")
    h.update(voice.encode("utf-8"))
    h.update(b"\x00")
    h.update((model or "").encode("utf-8"))
    h.update(b"\x00")
    h.update(api_key_fingerprint.encode("utf-8"))
    return h.hexdigest()


def api_key_fingerprint(key: str | None) -> str:
    """First 8 chars of SHA-256(key). Empty string if no key."""
    if not key:
        return ""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomic disk write: tempfile in same dir, then os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    try:
        os.write(fd, data)
        os.close(fd)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_secure(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Atomic write with O_NOFOLLOW, parent-dir 0700, ownership check.

    Used for the config file because it may contain API keys. Refuses to
    follow symlinks; refuses if the parent dir isn't owned by the current
    uid (defends against shared-machine TOCTOU).
    """
    parent = path.parent
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        st = os.lstat(parent)
    except OSError as e:
        raise ConfigError(f"cannot stat {parent}: {e}") from e
    if stat.S_ISLNK(st.st_mode):
        raise ConfigError(f"refusing: {parent} is a symlink")
    if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
        raise ConfigError(
            f"refusing: {parent} is not owned by current user"
        )
    # Tighten parent dir mode if it was loose.
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass

    fd, tmp_name = tempfile.mkstemp(
        dir=str(parent), prefix=path.name + ".", suffix=".tmp"
    )
    try:
        os.fchmod(fd, mode)
        os.write(fd, data)
        os.close(fd)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def estimate_cost(chars: int, provider: str, model: str | None) -> float:
    """Return USD cost for `chars` characters at the given provider rate."""
    rate = PROVIDER_RATES.get((provider, model))
    if rate is None:
        return 0.0
    return (chars / 1000.0) * rate.usd_per_1k_chars


def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = Counter(s)
    total = len(s)
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


def scan_for_secrets(text: str) -> list[str]:
    """Return a list of matched pattern names. Empty list = clean.

    Honors `# pitch-me:ignore-next-line` inline comments and includes a
    Shannon-entropy fallback for tokens ≥ 32 chars near a secret keyword.
    """
    matches: list[str] = []
    skip_next = False
    for raw_line in text.splitlines():
        if skip_next:
            skip_next = False
            continue
        if "# pitch-me:ignore-next-line" in raw_line:
            skip_next = True
            continue
        # Strip the ignore marker if it's elsewhere on the line.
        line = raw_line
        for name, pattern in SECRET_PATTERNS.items():
            if re.search(pattern, line):
                matches.append(name)
        # Entropy fallback.
        tokens = re.split(r"\s+", line)
        for i, tok in enumerate(tokens):
            if len(tok) < ENTROPY_MIN_TOKEN_LEN:
                continue
            if shannon_entropy(tok) < ENTROPY_THRESHOLD:
                continue
            window = " ".join(tokens[max(0, i - 3):i])
            if ENTROPY_PROXIMITY_KEYWORDS.search(window):
                matches.append("high_entropy")
    # Dedupe but preserve order.
    seen: set[str] = set()
    out: list[str] = []
    for m in matches:
        if m not in seen:
            seen.add(m)
            out.append(m)
    return out


def redact_for_log(text: str, max_len: int = 500) -> str:
    """Strip auth headers from `text` and truncate to `max_len` chars."""
    redacted = REDACT_HEADER_PATTERN.sub(
        lambda m: m.group(0).split(":")[0] + ": <redacted>", text
    )
    if len(redacted) > max_len:
        redacted = redacted[:max_len] + "...<truncated>"
    return redacted


# ---------------------------------------------------------------------------
# IO helpers
# ---------------------------------------------------------------------------


def _toml_escape_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def serialize_config(cfg: Config) -> bytes:
    """Hand-rolled TOML writer for the small Config dataclass."""
    lines: list[str] = []
    lines.append(f"provider = {_toml_escape_str(cfg.provider)}")
    lines.append(f"voice = {_toml_escape_str(cfg.voice)}")
    if cfg.model:
        lines.append(f"model = {_toml_escape_str(cfg.model)}")
    if cfg.instructions:
        lines.append(f"instructions = {_toml_escape_str(cfg.instructions)}")
    if cfg.openai_api_key:
        lines.append(f"openai_api_key = {_toml_escape_str(cfg.openai_api_key)}")
    if cfg.elevenlabs_api_key:
        lines.append(
            f"elevenlabs_api_key = {_toml_escape_str(cfg.elevenlabs_api_key)}"
        )
    lines.append("")
    lines.append("[max_cost_usd]")
    for k, v in cfg.max_cost_usd.items():
        lines.append(f"{k} = {v}")
    lines.append("")
    return "\n".join(lines).encode("utf-8")


def load_config(path: Path = CONFIG_PATH) -> Config | None:
    """Read the config TOML. Returns None if missing."""
    if not path.exists():
        return None
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"invalid TOML in {path}: {e}") from e

    provider = data.get("provider")
    voice = data.get("voice")
    if not provider or not voice:
        raise ConfigError(
            f"{path} missing required keys 'provider' and 'voice'"
        )
    max_cost = dict(DEFAULT_MAX_COST)
    if isinstance(data.get("max_cost_usd"), dict):
        for k, v in data["max_cost_usd"].items():
            if isinstance(v, (int, float)):
                max_cost[k] = float(v)
    return Config(
        provider=provider,
        voice=voice,
        model=data.get("model") or DEFAULT_MODELS.get(provider),
        instructions=data.get("instructions"),
        max_cost_usd=MappingProxyType(max_cost),
        openai_api_key=data.get("openai_api_key"),
        elevenlabs_api_key=data.get("elevenlabs_api_key"),
    )


def save_config(cfg: Config, path: Path = CONFIG_PATH) -> None:
    atomic_write_secure(path, serialize_config(cfg), mode=0o600)


def apply_env_overrides(cfg: Config) -> Config:
    """Layer PITCH_ME_* env vars over a loaded config."""
    provider = os.environ.get("PITCH_ME_PROVIDER", cfg.provider)
    voice = os.environ.get("PITCH_ME_VOICE", cfg.voice)
    model = os.environ.get("PITCH_ME_MODEL", cfg.model)
    max_cost = dict(cfg.max_cost_usd)
    for prov in ("openai", "elevenlabs", "say"):
        env_key = f"PITCH_ME_MAX_COST_{prov.upper()}"
        raw = os.environ.get(env_key)
        if raw is not None:
            try:
                max_cost[prov] = float(raw)
            except ValueError:
                log.warning("ignoring invalid %s=%r", env_key, raw)
    return replace(
        cfg,
        provider=provider,
        voice=voice,
        model=model,
        max_cost_usd=MappingProxyType(max_cost),
    )


def ensure_pitches_dir(cwd: Path) -> Path:
    pitches = cwd / ".pitches"
    pitches.mkdir(mode=0o700, exist_ok=True)
    # Tighten if pre-existing with looser mode.
    try:
        os.chmod(pitches, 0o700)
    except OSError:
        pass
    return pitches


def ensure_gitignore_entry(cwd: Path, entry: str = ".pitches/") -> bool:
    """Append `entry` to cwd's .gitignore if absent. Returns True if added.

    Returns False if it was already present or if no .gitignore exists
    (we don't *create* one — that's a more invasive change).
    """
    gitignore = cwd / ".gitignore"
    if not gitignore.exists():
        return False
    existing = gitignore.read_text(encoding="utf-8")
    if entry in existing.splitlines():
        return False
    with open(gitignore, "a", encoding="utf-8") as f:
        if not existing.endswith("\n"):
            f.write("\n")
        f.write(f"{entry}\n")
    return True


def append_audit_log(entry: Mapping[str, Any]) -> None:
    """Append one JSON line to the audit log. Best-effort; never raises."""
    try:
        AUDIT_LOG_PATH.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        line = json.dumps(dict(entry), sort_keys=True) + "\n"
        # Use 0600 if creating; preserve mode if existing.
        existed = AUDIT_LOG_PATH.exists()
        with open(AUDIT_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
        if not existed:
            try:
                os.chmod(AUDIT_LOG_PATH, 0o600)
            except OSError:
                pass
    except OSError as e:
        log.warning("audit log write failed: %s", e)


def detect_player() -> str | None:
    """Return the first available audio player on PATH, in preference order."""
    for binary in ("afplay", "mpv", "ffplay", "mpg123", "paplay"):
        path = shutil.which(binary)
        if path:
            return binary
    return None


def detect_ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def is_non_interactive() -> bool:
    return (
        os.environ.get("PITCH_ME_NON_INTERACTIVE") == "1"
        or not sys.stdin.isatty()
    )


def scrubbed_subprocess_env() -> dict[str, str]:
    """Copy os.environ minus any *_API_KEY-shaped variables.

    Used when spawning ffmpeg / afplay / etc. so API keys can't leak via
    env inheritance to child processes.
    """
    drop_suffix = "_API_KEY"
    drop_names = {"OPENAI_API_KEY", "ELEVENLABS_API_KEY"}
    return {
        k: v
        for k, v in os.environ.items()
        if not (k.endswith(drop_suffix) or k in drop_names)
    }


# ---------------------------------------------------------------------------
# Provider functions (Phase 2 stubs — raise NotImplementedError)
# ---------------------------------------------------------------------------


def synth_openai(chunk: Chunk, cfg: Config) -> bytes:
    raise NotImplementedError("OpenAI synthesis is Phase 2")


def synth_elevenlabs(chunk: Chunk, cfg: Config) -> bytes:
    raise NotImplementedError("ElevenLabs synthesis is Phase 2")


def synth_say(chunk: Chunk, cfg: Config, out_path: Path) -> None:
    raise NotImplementedError("macOS `say` synthesis is Phase 2")


PROVIDERS: Mapping[str, Callable[..., Any]] = MappingProxyType({
    "openai": synth_openai,
    "elevenlabs": synth_elevenlabs,
    "say": synth_say,
})


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


def synth_variant(plan_path: Path, variant: str, cfg: Config) -> SynthResult:
    """Top-level synthesis pipeline. Phase 2 work."""
    raise NotImplementedError(
        "synthesis is Phase 2; doctor and init are working today"
    )


def play_variant(plan_path: Path, variant: str, no_play: bool = False) -> dict[str, Any]:
    """Top-level playback. Phase 2 work."""
    raise NotImplementedError(
        "playback is Phase 2; doctor and init are working today"
    )


def run_wizard() -> Config:
    """Interactive first-run wizard. Caller must guarantee a TTY."""
    print("=== pitch-me first-run wizard ===")
    print()
    print("Privacy notice:")
    print("  Your pitch script (a narration Claude writes from your")
    print("  plan — never the raw plan) will be sent to the provider")
    print("  you pick. `say` (macOS) is local-only and sends nothing.")
    print()
    print("  OpenAI:     https://platform.openai.com/docs/guides/your-data")
    print("  ElevenLabs: https://elevenlabs.io/privacy")
    print()

    provider = _prompt_provider()
    voice = _prompt_voice(provider)

    openai_key: str | None = None
    elevenlabs_key: str | None = None
    if provider == "openai" and not os.environ.get("OPENAI_API_KEY"):
        openai_key = _prompt_key("OpenAI", "OPENAI_API_KEY")
    elif provider == "elevenlabs" and not os.environ.get("ELEVENLABS_API_KEY"):
        elevenlabs_key = _prompt_key("ElevenLabs", "ELEVENLABS_API_KEY")

    model = DEFAULT_MODELS.get(provider)
    instructions = DEFAULT_INSTRUCTIONS if provider == "openai" else None

    cfg = Config(
        provider=provider,
        voice=voice,
        model=model,
        instructions=instructions,
        max_cost_usd=MappingProxyType(dict(DEFAULT_MAX_COST)),
        openai_api_key=openai_key,
        elevenlabs_api_key=elevenlabs_key,
    )
    print()
    print("✓ config saved at", CONFIG_PATH)
    print("  re-run with `pitch-me reconfigure` to change provider/voice.")
    return cfg


def _prompt_provider() -> str:
    options = (("1", "openai", "OpenAI"),
               ("2", "elevenlabs", "ElevenLabs"),
               ("3", "say", "macOS say (local, free)"))
    while True:
        print("Choose TTS provider:")
        for num, _key, label in options:
            print(f"  {num}) {label}")
        choice = input("> ").strip()
        for num, key, _label in options:
            if choice == num:
                return key
        print(f"  '{choice}' not recognized; pick 1, 2, or 3.\n")


def _prompt_voice(provider: str) -> str:
    voices = WIZARD_VOICES[provider]
    print(f"\nAvailable voices for {provider}:")
    for i, (name, desc) in enumerate(voices, 1):
        print(f"  {i}) {name:10s} — {desc}")
    while True:
        raw = input(f"Pick voice (1-{len(voices)}, default 1): ").strip() or "1"
        if raw.isdigit() and 1 <= int(raw) <= len(voices):
            return voices[int(raw) - 1][0]
        print(f"  '{raw}' not in range; pick 1-{len(voices)}.\n")


def _prompt_key(provider_label: str, env_name: str) -> str | None:
    print(f"\n{env_name} is not set in your environment.")
    key = getpass.getpass(f"Paste {provider_label} API key (input hidden): ").strip()
    if not key:
        raise ConfigError(f"no {provider_label} API key provided")
    store = input(
        "Store in ~/.config/pitch-me/config.toml (mode 0600)? [y/N]: "
    ).strip().lower()
    if store == "y":
        return key
    print(f"  → add this to your shell init instead: export {env_name}=...")
    return None


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace) -> int:
    """Read-only environment validation. Exits 0 healthy, 7 dependency-missing."""
    py = sys.version_info
    py_version = f"{py.major}.{py.minor}.{py.micro}"
    py_ok = py >= (3, 11)
    ffmpeg = detect_ffmpeg()
    player = detect_player()
    config_status = "ready" if CONFIG_PATH.exists() else "missing"

    cwd = Path.cwd()
    pitches_dir = cwd / ".pitches"
    pitches_status = "ready" if pitches_dir.exists() else "missing"

    gitignore_path = cwd / ".gitignore"
    if gitignore_path.exists():
        text = gitignore_path.read_text(encoding="utf-8")
        gitignore_status = "present" if ".pitches/" in text.splitlines() else "missing"
    else:
        gitignore_status = "no-gitignore"

    ok = py_ok and ffmpeg is not None and player is not None

    result: dict[str, Any] = {
        "ok": ok,
        "python_version": py_version,
        "python_ok": py_ok,
        "ffmpeg": ffmpeg,
        "player": player,
        "config": config_status,
        "pitches_dir": pitches_status,
        "gitignore_entry": gitignore_status,
        "platform": platform.system().lower(),
    }
    hint: str | None = None
    if not py_ok:
        hint = "upgrade Python to 3.11+ (tomllib is stdlib only there)"
    elif ffmpeg is None:
        hint = "install ffmpeg (brew install ffmpeg / apt install ffmpeg)"
    elif player is None:
        hint = "install an audio player: mpv, mpg123, ffplay, or paplay"
    elif config_status == "missing":
        hint = "run `pitch-me init` to set up provider, voice, and key"
    if hint:
        result["hint"] = hint

    if args.json:
        emit_json(result)
    else:
        status = "OK" if ok else "ATTENTION NEEDED"
        print(f"pitch-me doctor: {status}")
        print(f"  Python:         {py_version}  {'OK' if py_ok else 'need 3.11+'}")
        print(f"  ffmpeg:         {ffmpeg or 'not found'}")
        print(f"  audio player:   {player or 'not found'}")
        print(f"  config:         {config_status}")
        print(f"  .pitches/:      {pitches_status}")
        print(f"  .gitignore:     {gitignore_status}")
        if hint:
            print(f"  hint:           {hint}")

    return 0 if ok else 7


def cmd_init(args: argparse.Namespace) -> int:
    if is_non_interactive():
        raise ConfigError(
            "first-run wizard requires a TTY. Set PITCH_ME_PROVIDER, "
            "PITCH_ME_VOICE, and the relevant API key env var, then call "
            "`pitch-me doctor --json` to verify."
        )
    cfg = run_wizard()
    save_config(cfg)
    if args.json:
        emit_json({"ok": True, "config": str(CONFIG_PATH), "provider": cfg.provider})
    return 0


def cmd_synth(args: argparse.Namespace) -> int:
    raise NotImplementedError(
        "synth is Phase 2 — install v0.2 once it ships, or follow the plan "
        "to implement provider functions."
    )


def cmd_play(args: argparse.Namespace) -> int:
    raise NotImplementedError(
        "play is Phase 2 — install v0.2 once it ships."
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def emit_json(payload: Mapping[str, Any]) -> None:
    print(json.dumps(dict(payload), sort_keys=True))


def emit_error(exc: PitchMeError, *, as_json: bool, hint: str | None = None) -> None:
    if as_json:
        payload: dict[str, Any] = {
            "ok": False,
            "error": type(exc).__name__,
            "exit_code": exc.exit_code,
            "message": redact_for_log(str(exc)),
        }
        if hint:
            payload["hint"] = hint
        emit_json(payload)
    else:
        sys.stderr.write(f"pitch-me: {type(exc).__name__}: {exc}\n")
        if hint:
            sys.stderr.write(f"  hint: {hint}\n")


_HINTS_BY_EXCEPTION: Mapping[type, str] = {
    ConfigError: "run `pitch-me reconfigure` or check ~/.config/pitch-me/config.toml",
    PlanNotFoundError: "pass an absolute --plan path that exists on disk",
    ProviderError: "check your API key, rate limits, and network",
    SecretDetectedError: "pitch script contained a likely secret; use --allow-secrets only after manual review",
    CostCeilingError: "raise the per-provider max_cost_usd, or use --provider say for free synthesis",
    DependencyMissingError: "install ffmpeg / an audio player / Python 3.11+",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pitch-me",
        description="Generate narrated audio pitches from plan markdown.",
    )
    parser.add_argument(
        "--version", action="version", version=f"pitch-me {__version__}"
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true",
        help="bump logging to DEBUG on stderr",
    )
    parser.add_argument(
        "--non-interactive", action="store_true",
        help="never prompt; fail with structured error if a prompt would be required",
    )

    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_doctor = sub.add_parser("doctor", help="read-only environment validation")
    p_doctor.add_argument("--json", action="store_true", help="emit JSON output")
    p_doctor.set_defaults(func=cmd_doctor)

    p_init = sub.add_parser("init", help="interactive first-run wizard")
    p_init.add_argument("--json", action="store_true", help="emit JSON output")
    p_init.set_defaults(func=cmd_init)
    p_reconf = sub.add_parser("reconfigure", help="alias for `init`")
    p_reconf.add_argument("--json", action="store_true", help="emit JSON output")
    p_reconf.set_defaults(func=cmd_init)

    p_synth = sub.add_parser("synth", help="synthesize an audio pitch (Phase 2)")
    p_synth.add_argument("--plan", required=True, help="absolute path to the plan markdown")
    p_synth.add_argument(
        "--variant", required=True, choices=("short", "deep"),
        help="which pitch to synthesize",
    )
    p_synth.add_argument("--force", action="store_true", help="ignore cache, re-synthesize")
    p_synth.add_argument(
        "--allow-secrets", action="store_true",
        help="proceed even if the pitch script matched a secret pattern",
    )
    p_synth.add_argument("--json", action="store_true", help="emit JSON output")
    p_synth.set_defaults(func=cmd_synth)

    p_play = sub.add_parser("play", help="play a previously synthesized pitch (Phase 2)")
    p_play.add_argument("--plan", required=True, help="absolute path to the plan markdown")
    p_play.add_argument(
        "--variant", required=True, choices=("short", "deep"),
        help="which pitch to play",
    )
    p_play.add_argument("--no-play", action="store_true", help="skip playback; print path only")
    p_play.add_argument("--json", action="store_true", help="emit JSON output")
    p_play.set_defaults(func=cmd_play)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    log_level = (
        os.environ.get("PITCH_ME_LOG_LEVEL")
        or ("DEBUG" if args.verbose else "WARNING")
    )
    logging.basicConfig(
        level=getattr(logging, log_level, logging.WARNING),
        format="%(name)s: %(message)s",
        stream=sys.stderr,
    )

    if args.non_interactive:
        os.environ["PITCH_ME_NON_INTERACTIVE"] = "1"

    as_json = bool(getattr(args, "json", False))

    try:
        return int(args.func(args))
    except PitchMeError as e:
        hint = _HINTS_BY_EXCEPTION.get(type(e))
        emit_error(e, as_json=as_json, hint=hint)
        return e.exit_code
    except NotImplementedError as e:
        # Phase 2 subcommands return as a generic PitchMeError-shaped failure
        # to keep the contract stable.
        wrapped = PitchMeError(str(e))
        emit_error(wrapped, as_json=as_json, hint="this subcommand is Phase 2")
        return wrapped.exit_code
    except KeyboardInterrupt:
        sys.stderr.write("\npitch-me: interrupted\n")
        return 130
