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
import concurrent.futures
import datetime
import getpass
import hashlib
import json
import logging
import math
import os
import platform
import random
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping, NoReturn, TypeVar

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
# HTTP + retry
# ---------------------------------------------------------------------------


USER_AGENT = f"pitch-me/{__version__} (+https://github.com/benbowler/agent-pitch-me)"
HTTP_TIMEOUT_SEC = 60.0

T = TypeVar("T")


def http_post_json(
    url: str,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    *,
    timeout: float = HTTP_TIMEOUT_SEC,
) -> bytes:
    """POST a JSON body and return the response bytes.

    Raises `TransientProviderError` on 429/5xx (retryable),
    `ProviderError` on 4xx / TLS / connection failures. Auth headers are
    never logged; server response bodies are truncated + redacted before
    being surfaced in exception messages.
    """
    payload = json.dumps(dict(body)).encode("utf-8")
    req_headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        **dict(headers),
    }
    req = urllib.request.Request(url, data=payload, headers=req_headers, method="POST")
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raw = e.read() if hasattr(e, "read") else b""
        msg = redact_for_log(raw.decode("utf-8", errors="replace"))
        if e.code == 429 or 500 <= e.code < 600:
            raise TransientProviderError(
                f"{e.code} from {url}: {msg}"
            ) from e
        raise ProviderError(f"{e.code} from {url}: {msg}") from e
    except urllib.error.URLError as e:
        raise ProviderError(f"network error talking to {url}: {e.reason}") from e
    except (ssl.SSLError, TimeoutError) as e:
        raise TransientProviderError(f"transient transport error: {e}") from e


def with_retries(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    delays: tuple[float, ...] = RETRY_DELAYS,
    retry_on: tuple[type[Exception], ...] = (TransientProviderError,),
) -> T:
    """Call `fn`; retry on `retry_on` with jittered backoff. Plain function
    by design — kieran-python-reviewer: retries belong visible at the
    call site where cost is reasoned about, not hidden behind a decorator.
    """
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except retry_on as e:
            last_exc = e
            if attempt == attempts - 1:
                break
            delay = delays[min(attempt, len(delays) - 1)]
            jitter = random.uniform(0.7, 1.3)
            sleep_for = delay * jitter
            log.warning(
                "transient failure (attempt %d/%d): %s; retrying in %.1fs",
                attempt + 1, attempts, e, sleep_for,
            )
            time.sleep(sleep_for)
    assert last_exc is not None  # `attempts >= 1` always sets last_exc
    raise last_exc


# ---------------------------------------------------------------------------
# Provider functions
# ---------------------------------------------------------------------------


def synth_openai(chunk: Chunk, cfg: Config) -> bytes:
    """POST one chunk to OpenAI /v1/audio/speech; return MP3 bytes."""
    key = cfg.api_key()
    if not key:
        raise ConfigError(
            "OpenAI provider selected but no API key found in env or config"
        )
    model = cfg.model or DEFAULT_MODELS["openai"] or "gpt-4o-mini-tts"
    body: dict[str, Any] = {
        "model": model,
        "input": chunk.text,
        "voice": cfg.voice,
        "response_format": "mp3",
    }
    if cfg.instructions and model == "gpt-4o-mini-tts":
        body["instructions"] = cfg.instructions
    return with_retries(lambda: http_post_json(
        "https://api.openai.com/v1/audio/speech",
        body,
        headers={"Authorization": f"Bearer {key}"},
    ))


def resolve_elevenlabs_voice_id(name_or_id: str, cfg: Config) -> str:
    """Resolve an ElevenLabs voice name to its ID. Returns input as-is if
    it already looks like an ID (matches `[A-Za-z0-9]{20}`)."""
    if re.fullmatch(r"[A-Za-z0-9]{20}", name_or_id):
        return name_or_id
    cached = ELEVENLABS_VOICE_IDS.get(name_or_id)
    if cached:
        return cached
    raise ConfigError(
        f"ElevenLabs voice {name_or_id!r} not in the curated list. "
        f"Use one of: {', '.join(ELEVENLABS_VOICE_IDS)} or paste a raw voice ID."
    )


def synth_elevenlabs(chunk: Chunk, cfg: Config) -> bytes:
    """POST one chunk to ElevenLabs /v1/text-to-speech/{voice_id}; return MP3 bytes."""
    key = cfg.api_key()
    if not key:
        raise ConfigError(
            "ElevenLabs provider selected but no API key found in env or config"
        )
    voice_id = resolve_elevenlabs_voice_id(cfg.voice, cfg)
    model = cfg.model or DEFAULT_MODELS["elevenlabs"] or "eleven_multilingual_v2"
    url = (
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
        f"?output_format=mp3_44100_128"
    )
    body = {
        "text": chunk.text,
        "model_id": model,
        "voice_settings": {
            "stability": 0.5,
            "similarity_boost": 0.75,
        },
    }
    return with_retries(lambda: http_post_json(
        url,
        body,
        headers={"xi-api-key": key, "Accept": "audio/mpeg"},
    ))


def synth_say(text: str, voice: str, out_path: Path) -> None:
    """Synthesize via macOS `say`, then convert AIFF → M4A via afconvert.

    `say` has no character cap that matters for our sizes, so we feed the
    whole script in one shot — no chunking needed for this provider.
    """
    if platform.system() != "Darwin":
        raise DependencyMissingError(
            "macOS `say` provider only works on macOS (Darwin)"
        )
    if shutil.which("say") is None:
        raise DependencyMissingError("`say` not found on PATH")
    if shutil.which("afconvert") is None:
        raise DependencyMissingError("`afconvert` not found on PATH")

    with tempfile.TemporaryDirectory() as td:
        aiff = Path(td) / "out.aiff"
        # Write text to a file to avoid argv-length / quoting concerns.
        text_file = Path(td) / "text.txt"
        text_file.write_text(text, encoding="utf-8")
        subprocess.run(
            ["say", "-v", voice, "-o", str(aiff), "-f", str(text_file)],
            check=True, env=scrubbed_subprocess_env(),
            capture_output=True, text=True,
        )
        # AIFF → M4A (AAC in MP4 container)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_m4a = out_path.with_suffix(out_path.suffix + ".tmp")
        try:
            subprocess.run(
                ["afconvert", "-f", "m4af", "-d", "aac", str(aiff), str(tmp_m4a)],
                check=True, env=scrubbed_subprocess_env(),
                capture_output=True, text=True,
            )
            os.replace(tmp_m4a, out_path)
        except Exception:
            if tmp_m4a.exists():
                tmp_m4a.unlink()
            raise


PROVIDERS: Mapping[str, Callable[..., Any]] = MappingProxyType({
    "openai": synth_openai,
    "elevenlabs": synth_elevenlabs,
    "say": synth_say,
})


# Per-provider output file extension. `say` ships .m4a (built-in
# afconvert); cloud providers ship .mp3.
PROVIDER_EXTENSION: Mapping[str, str] = MappingProxyType({
    "openai": "mp3",
    "elevenlabs": "mp3",
    "say": "m4a",
})


# ---------------------------------------------------------------------------
# ffmpeg concat + per-chunk cache + output cache
# ---------------------------------------------------------------------------


def ffmpeg_concat(chunk_paths: list[Path], out_path: Path) -> None:
    """Concatenate chunk audio files via ffmpeg's concat demuxer.

    Atomic: writes to `<out>.tmp` then `os.replace`. Subprocess env is
    scrubbed of API keys.
    """
    ffmpeg = detect_ffmpeg()
    if ffmpeg is None:
        raise DependencyMissingError(
            "ffmpeg is required to concatenate multi-chunk audio "
            "(brew install ffmpeg / apt install ffmpeg)"
        )
    if not chunk_paths:
        raise PitchMeError("ffmpeg_concat called with no chunks")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", suffix=".txt", delete=False, encoding="utf-8",
    ) as listf:
        for p in chunk_paths:
            # Escape single quotes per ffmpeg concat demuxer rules.
            esc = str(p.resolve()).replace("'", "'\\''")
            listf.write(f"file '{esc}'\n")
        list_path = Path(listf.name)
    tmp_out = out_path.with_suffix(out_path.suffix + ".tmp")
    try:
        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "concat", "-safe", "0",
                "-i", str(list_path),
                "-c", "copy",
                str(tmp_out),
            ],
            check=True, env=scrubbed_subprocess_env(),
            capture_output=True, text=True,
        )
        os.replace(tmp_out, out_path)
    except subprocess.CalledProcessError as e:
        if tmp_out.exists():
            tmp_out.unlink()
        stderr = redact_for_log(e.stderr or "")
        raise PitchMeError(f"ffmpeg concat failed: {stderr}") from e
    finally:
        try:
            list_path.unlink()
        except OSError:
            pass


def chunk_cache_dir(plan_root: Path, slug: str, variant: str) -> Path:
    return plan_root / ".pitches" / ".cache" / f"{slug}-{variant}"


def chunk_cache_path(
    cache_dir: Path, index: int, chunk_text: str, cfg: Config, ext: str,
) -> Path:
    """Cache key: content hash + provider + voice + model.

    Different chunks have different text → different hashes naturally.
    Index is part of the filename for ordering / debugging only.
    """
    h = hashlib.sha256()
    h.update(chunk_text.encode("utf-8"))
    h.update(b"\x00")
    h.update(cfg.provider.encode("utf-8"))
    h.update(b"\x00")
    h.update(cfg.voice.encode("utf-8"))
    h.update(b"\x00")
    h.update((cfg.model or "").encode("utf-8"))
    fingerprint = h.hexdigest()[:16]
    return cache_dir / f"chunk-{index:02d}-{fingerprint}.{ext}"


def cleanup_stale_chunk_cache(cache_dir: Path, keep_paths: set[Path]) -> None:
    """Remove cache files not in `keep_paths`. Best-effort."""
    if not cache_dir.exists():
        return
    for p in cache_dir.iterdir():
        if p.is_file() and p not in keep_paths:
            try:
                p.unlink()
            except OSError:
                pass


def output_meta_path(out_path: Path) -> Path:
    return out_path.with_suffix(out_path.suffix + ".meta.json")


def load_output_meta(out_path: Path) -> dict[str, Any] | None:
    meta = output_meta_path(out_path)
    if not meta.exists():
        return None
    try:
        return json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def save_output_meta(out_path: Path, meta: Mapping[str, Any]) -> None:
    atomic_write_bytes(
        output_meta_path(out_path),
        (json.dumps(dict(meta), sort_keys=True) + "\n").encode("utf-8"),
    )


# ---------------------------------------------------------------------------
# Consent re-prompt + cost guardrail
# ---------------------------------------------------------------------------


def load_consent() -> dict[str, str]:
    """Return {plan_path: last_approved_sha256}."""
    if not CONSENT_PATH.exists():
        return {}
    try:
        with open(CONSENT_PATH, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    approved = data.get("approved", {})
    if not isinstance(approved, dict):
        return {}
    return {str(k): str(v) for k, v in approved.items() if isinstance(v, str)}


def save_consent(state: Mapping[str, str]) -> None:
    lines = ["[approved]"]
    for k, v in state.items():
        lines.append(f"{_toml_escape_str(k)} = {_toml_escape_str(v)}")
    lines.append("")
    atomic_write_secure(CONSENT_PATH, "\n".join(lines).encode("utf-8"), mode=0o600)


def check_consent_or_prompt(
    plan_path: Path,
    script_sha256: str,
    provider: str,
    *,
    non_interactive: bool,
) -> None:
    """Prompt the user once per (plan, script-hash, provider) tuple.

    `say` provider is local-only and exempt.
    """
    if provider == "say":
        return
    key = str(plan_path.resolve())
    state = load_consent()
    if state.get(key) == script_sha256:
        return
    if non_interactive:
        raise ConfigError(
            f"plan content changed since last approval (or never approved); "
            f"--non-interactive mode cannot prompt for consent. Re-run "
            f"interactively or set PITCH_ME_AUTO_CONSENT=1 to suppress."
        )
    if os.environ.get("PITCH_ME_AUTO_CONSENT") == "1":
        log.warning("auto-consent enabled via PITCH_ME_AUTO_CONSENT=1")
        state[key] = script_sha256
        save_consent(state)
        return
    print(
        f"\nPlan content has changed (or hasn't been approved before).\n"
        f"  plan:     {plan_path}\n"
        f"  provider: {provider}\n"
        f"This sends ~the pitch script~ to {provider} (never the raw plan)."
    )
    answer = input("Send? [y/N]: ").strip().lower()
    if answer != "y":
        raise PitchMeError("consent declined; nothing was sent")
    state[key] = script_sha256
    save_consent(state)


def check_cost_or_prompt(
    estimated_usd: float,
    cfg: Config,
    *,
    non_interactive: bool,
) -> None:
    ceiling = cfg.cost_ceiling()
    if estimated_usd <= ceiling:
        return
    if non_interactive:
        raise CostCeilingError(
            f"estimated ${estimated_usd:.3f} > ceiling ${ceiling:.3f} for "
            f"provider {cfg.provider}; raise PITCH_ME_MAX_COST_"
            f"{cfg.provider.upper()} or use --provider say",
            estimated_usd, ceiling,
        )
    print(
        f"\nEstimated cost ${estimated_usd:.3f} is above the per-provider\n"
        f"ceiling of ${ceiling:.3f} (provider={cfg.provider}, model={cfg.model})."
    )
    answer = input("Proceed anyway? [y/N]: ").strip().lower()
    if answer != "y":
        raise CostCeilingError(
            "user declined cost prompt", estimated_usd, ceiling,
        )


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


PITCH_SCRIPT_ALLOWED_KEYS: frozenset[str] = frozenset({
    "schema", "slug", "variant", "plan", "target_seconds", "target_words",
})


def parse_pitch_script(text: str, *, source: Path) -> tuple[dict[str, Any], str]:
    """Split frontmatter (between `---` markers) and body. Returns (meta, body).

    Strict allow-list on frontmatter keys (architecture reviewer's
    requirement). Unknown keys → ConfigError with line number.
    """
    if not text.startswith("---"):
        raise ConfigError(
            f"{source}: pitch script must start with YAML frontmatter (`---`)"
        )
    lines = text.splitlines(keepends=True)
    # Find the closing `---`
    end_idx: int | None = None
    for i, line in enumerate(lines[1:], start=2):
        if line.strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        raise ConfigError(f"{source}: unclosed frontmatter block")

    meta: dict[str, Any] = {}
    for lineno, raw in enumerate(lines[1:end_idx - 1], start=2):
        line = raw.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            raise ConfigError(
                f"{source}:{lineno}: expected `key: value`, got {line!r}"
            )
        key, _, val = line.partition(":")
        key = key.strip()
        val = val.strip()
        if key not in PITCH_SCRIPT_ALLOWED_KEYS:
            raise ConfigError(
                f"{source}:{lineno}: unknown frontmatter key {key!r}; "
                f"allowed: {sorted(PITCH_SCRIPT_ALLOWED_KEYS)}"
            )
        # Coerce numerics naturally.
        try:
            meta[key] = int(val)
        except ValueError:
            meta[key] = val.strip('"').strip("'")
    body = "".join(lines[end_idx:])
    return meta, body


def find_pitch_script(plan_path: Path, slug: str, variant: str) -> Path:
    candidate = plan_path.parent.parent / ".pitches" / f"{slug}-{variant}.md"
    if candidate.exists():
        return candidate
    # Fallback: relative to cwd (the slash command writes there).
    candidate2 = Path.cwd() / ".pitches" / f"{slug}-{variant}.md"
    if candidate2.exists():
        return candidate2
    raise PlanNotFoundError(
        f"pitch script missing: expected `.pitches/{slug}-{variant}.md` "
        f"relative to plan or cwd"
    )


def synth_variant(
    plan_path: Path,
    variant: str,
    cfg: Config,
    *,
    force: bool = False,
    allow_secrets: bool = False,
    non_interactive: bool = False,
) -> SynthResult:
    """Top-level synthesis: read script → secrets → consent → cost →
    chunk → concurrent provider calls (with per-chunk cache) → concat →
    write meta + audit. Returns a SynthResult.
    """
    if not plan_path.is_absolute():
        raise PlanNotFoundError(f"--plan must be an absolute path, got {plan_path}")
    if not plan_path.exists():
        raise PlanNotFoundError(f"plan not found: {plan_path}")

    slug = slugify(plan_path.name)
    pitches_root = ensure_pitches_dir(Path.cwd())
    script_path = pitches_root / f"{slug}-{variant}.md"
    if not script_path.exists():
        raise PlanNotFoundError(
            f"pitch script not found at {script_path}; the slash command "
            f"is responsible for writing it before calling synth"
        )

    text = script_path.read_text(encoding="utf-8")
    meta, body = parse_pitch_script(text, source=script_path)
    body = body.strip()
    if not body:
        raise PlanNotFoundError(f"pitch script body is empty: {script_path}")

    # Secret scan (skip for say — local-only).
    if cfg.provider != "say":
        matches = scan_for_secrets(body)
        if matches and not allow_secrets:
            raise SecretDetectedError(
                f"pitch script matched secret pattern(s): {', '.join(matches)}. "
                f"Refusing to send to {cfg.provider}. Edit the script or pass "
                f"--allow-secrets after manual review.",
                pattern_name=matches[0],
            )

    fingerprint = api_key_fingerprint(cfg.api_key())
    script_sha = hash_script(body, cfg.provider, cfg.voice, cfg.model, fingerprint)

    # Output path. Extension depends on provider.
    ext = PROVIDER_EXTENSION[cfg.provider]
    out_path = pitches_root / f"{slug}-{variant}.{ext}"

    # Cache check (full-script hash).
    cached_meta = load_output_meta(out_path)
    if (
        not force
        and out_path.exists()
        and cached_meta
        and cached_meta.get("script_sha256") == script_sha
    ):
        log.info("cache hit: %s", out_path)
        return SynthResult(
            path=out_path,
            variant=variant,
            provider=cfg.provider,
            model=cfg.model,
            voice=cfg.voice,
            chunks=int(cached_meta.get("chunks", 0)),
            bytes=int(cached_meta.get("bytes", out_path.stat().st_size)),
            duration_sec=float(cached_meta.get("duration_sec", 0.0)),
            cost_usd=float(cached_meta.get("cost_usd", 0.0)),
            cached=True,
            script_sha256=script_sha,
        )

    # Consent (cloud providers only).
    check_consent_or_prompt(
        plan_path, script_sha, cfg.provider, non_interactive=non_interactive,
    )

    # Cost estimate + guardrail.
    estimated = estimate_cost(len(body), cfg.provider, cfg.model)
    check_cost_or_prompt(estimated, cfg, non_interactive=non_interactive)

    start = time.monotonic()

    if cfg.provider == "say":
        # `say` has no realistic char cap; one shot, no concat.
        synth_say(body, cfg.voice, out_path)
        chunks_count = 1
    else:
        # Cloud providers: chunk + concurrent synth + ffmpeg concat.
        chunks = chunk_script(body)
        if not chunks:
            raise PlanNotFoundError("script produced no chunks")
        chunks_count = len(chunks)

        cache_dir = chunk_cache_dir(Path.cwd(), slug, variant)
        cache_dir.mkdir(parents=True, exist_ok=True)
        keep_paths: set[Path] = set()

        # Plan each chunk's cache path.
        chunk_paths: list[Path] = []
        to_synth: list[tuple[int, Path]] = []
        for ch in chunks:
            cp = chunk_cache_path(cache_dir, ch.index, ch.text, cfg, ext)
            chunk_paths.append(cp)
            keep_paths.add(cp)
            if not cp.exists():
                to_synth.append((ch.index, cp))

        if to_synth:
            workers = PROVIDER_CONCURRENCY.get(cfg.provider, 1)
            log.info(
                "synthesizing %d/%d chunks via %s (workers=%d)",
                len(to_synth), len(chunks), cfg.provider, workers,
            )
            provider_fn = PROVIDERS[cfg.provider]
            errors: list[Exception] = []
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=workers,
            ) as pool:
                future_to_index = {
                    pool.submit(provider_fn, chunks[i], cfg): (i, cp)
                    for i, cp in to_synth
                }
                for fut in concurrent.futures.as_completed(future_to_index):
                    i, cp = future_to_index[fut]
                    try:
                        data = fut.result()
                        atomic_write_bytes(cp, data)
                    except Exception as e:
                        errors.append(e)
            if errors:
                # Surface the first; remaining chunks are still cached
                # so a re-run can pick up from where this failed.
                raise errors[0]

        ffmpeg_concat(chunk_paths, out_path)
        # Keep cache directory tidy: drop chunks not in this run.
        cleanup_stale_chunk_cache(cache_dir, keep_paths)

    duration = time.monotonic() - start
    size = out_path.stat().st_size
    meta_record = {
        "script_sha256": script_sha,
        "provider": cfg.provider,
        "model": cfg.model,
        "voice": cfg.voice,
        "chunks": chunks_count,
        "bytes": size,
        "duration_sec": round(duration, 3),
        "cost_usd": round(estimated, 4),
    }
    save_output_meta(out_path, meta_record)

    if cfg.provider != "say":
        append_audit_log({
            "timestamp": datetime.datetime.now(datetime.timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%SZ"),
            "provider": cfg.provider,
            "model": cfg.model,
            "voice": cfg.voice,
            "plan": str(plan_path),
            "variant": variant,
            "chunks": chunks_count,
            "bytes": size,
            "cost_usd": round(estimated, 4),
            "script_sha256": script_sha,
        })

    return SynthResult(
        path=out_path,
        variant=variant,
        provider=cfg.provider,
        model=cfg.model,
        voice=cfg.voice,
        chunks=chunks_count,
        bytes=size,
        duration_sec=duration,
        cost_usd=estimated,
        cached=False,
        script_sha256=script_sha,
    )


def find_output_file(slug: str, variant: str) -> Path:
    """Find the audio file. Prefer .mp3, fall back to .m4a."""
    pitches = Path.cwd() / ".pitches"
    for ext in ("mp3", "m4a"):
        p = pitches / f"{slug}-{variant}.{ext}"
        if p.exists():
            return p
    raise PlanNotFoundError(
        f"no audio at .pitches/{slug}-{variant}.{{mp3,m4a}}; "
        f"run `synth` first"
    )


def play_variant(
    plan_path: Path, variant: str, *, no_play: bool = False,
) -> dict[str, Any]:
    """Locate the audio file for (slug, variant) and play it foreground."""
    if not plan_path.is_absolute():
        raise PlanNotFoundError(f"--plan must be an absolute path, got {plan_path}")
    slug = slugify(plan_path.name)
    audio = find_output_file(slug, variant)
    if no_play or os.environ.get("PITCH_ME_NO_PLAY") == "1":
        return {
            "ok": True, "path": str(audio), "variant": variant,
            "played": False, "player": None,
        }
    player = detect_player()
    if player is None:
        # Not fatal: print the path and exit OK.
        return {
            "ok": True, "path": str(audio), "variant": variant,
            "played": False, "player": None,
            "hint": f"no audio player found; open manually: {audio}",
        }
    try:
        subprocess.run(
            [player, str(audio)],
            check=True, env=scrubbed_subprocess_env(),
        )
    except subprocess.CalledProcessError as e:
        raise PitchMeError(f"playback failed via {player}: {e}") from e
    return {
        "ok": True, "path": str(audio), "variant": variant,
        "played": True, "player": player,
    }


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


def _load_effective_config() -> Config:
    """Load config from disk + env-bootstrap, applying env overrides last.

    If no config file exists, build a minimal Config from env-bootstrap
    vars (PITCH_ME_PROVIDER, PITCH_ME_VOICE). Raise ConfigError if even
    those are missing.
    """
    cfg = load_config()
    if cfg is None:
        provider = os.environ.get("PITCH_ME_PROVIDER")
        voice = os.environ.get("PITCH_ME_VOICE")
        if not provider or not voice:
            raise ConfigError(
                "no config and no env bootstrap. Either run `pitch-me init` "
                "or set PITCH_ME_PROVIDER and PITCH_ME_VOICE."
            )
        cfg = Config(
            provider=provider,
            voice=voice,
            model=os.environ.get("PITCH_ME_MODEL") or DEFAULT_MODELS.get(provider),
            instructions=DEFAULT_INSTRUCTIONS if provider == "openai" else None,
        )
    return apply_env_overrides(cfg)


def cmd_synth(args: argparse.Namespace) -> int:
    cfg = _load_effective_config()
    plan = Path(args.plan)
    result = synth_variant(
        plan, args.variant, cfg,
        force=args.force,
        allow_secrets=args.allow_secrets,
        non_interactive=is_non_interactive(),
    )
    payload = {
        "ok": True,
        "path": str(result.path),
        "variant": result.variant,
        "provider": result.provider,
        "model": result.model,
        "voice": result.voice,
        "chunks": result.chunks,
        "bytes": result.bytes,
        "duration_sec": round(result.duration_sec, 3),
        "cost_usd": round(result.cost_usd, 4),
        "cached": result.cached,
        "script_sha256": result.script_sha256,
    }
    if args.json:
        emit_json(payload)
    else:
        marker = "cached" if result.cached else "synthesized"
        print(
            f"{marker} {result.variant} pitch → {result.path} "
            f"({result.chunks} chunk{'s' if result.chunks != 1 else ''}, "
            f"{result.bytes} bytes, ${result.cost_usd:.3f})"
        )
    return 0


def cmd_play(args: argparse.Namespace) -> int:
    plan = Path(args.plan)
    payload = play_variant(plan, args.variant, no_play=args.no_play)
    if args.json:
        emit_json(payload)
    else:
        if payload.get("played"):
            print(f"played {payload['variant']} pitch via {payload['player']}")
        else:
            print(f"audio: {payload['path']}")
            if "hint" in payload:
                print(f"  {payload['hint']}")
    return 0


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
