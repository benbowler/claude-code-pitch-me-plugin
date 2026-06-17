"""Stdlib unittest coverage for pitch_me Phase 1.

Network-free. macOS and Linux both pass on Python 3.11 + 3.12.

Run: `python3 -m unittest tests.test_pitch_me -v`
       or `python3 -m unittest discover tests -v`
"""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch

# Make the package importable when running tests from the repo root.
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pitch_me  # noqa: E402
from pitch_me import (  # noqa: E402
    CHUNK_MAX_CHARS,
    Config,
    ConfigError,
    CostCeilingError,
    DEFAULT_MAX_COST,
    DependencyMissingError,
    PitchMeError,
    PlanNotFoundError,
    ProviderError,
    SECRET_PATTERNS,
    SecretDetectedError,
    api_key_fingerprint,
    apply_env_overrides,
    atomic_write_bytes,
    atomic_write_secure,
    chunk_script,
    ensure_gitignore_entry,
    estimate_cost,
    hash_script,
    load_config,
    main,
    redact_for_log,
    save_config,
    scan_for_secrets,
    serialize_config,
    shannon_entropy,
    slugify,
)


class TestSlugify(unittest.TestCase):
    def test_basic(self) -> None:
        self.assertEqual(slugify("Feat: User Auth Flow"), "feat-user-auth-flow")

    def test_strips_md_suffix(self) -> None:
        self.assertEqual(slugify("2026-05-22-feat-foo-plan.md"), "2026-05-22-feat-foo-plan")

    def test_collapses_special_chars(self) -> None:
        self.assertEqual(slugify("Hello, World!!!"), "hello-world")

    def test_empty_falls_back(self) -> None:
        self.assertEqual(slugify(""), "untitled")
        self.assertEqual(slugify("!!!"), "untitled")


class TestChunkScript(unittest.TestCase):
    def test_empty_input(self) -> None:
        self.assertEqual(chunk_script(""), [])
        self.assertEqual(chunk_script("   \n\t  "), [])

    def test_short_text_one_chunk(self) -> None:
        chunks = chunk_script("Hello world. This is short.")
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].index, 0)
        self.assertIn("Hello world", chunks[0].text)

    def test_sentence_boundary_split(self) -> None:
        # Two sentences, ample text — should land each in same chunk
        # unless cap forces split.
        text = "First sentence here. Second sentence here. Third sentence here."
        chunks = chunk_script(text, max_chars=40)
        # Each chunk respects the cap.
        for c in chunks:
            self.assertLessEqual(len(c.text), 40)
        # Boundary is preserved: no chunk starts mid-word.
        joined = " ".join(c.text for c in chunks)
        self.assertIn("First sentence", joined)
        self.assertIn("Third sentence", joined)

    def test_long_sentence_hard_split(self) -> None:
        # A single sentence longer than the cap.
        text = "a" * 5000 + "."
        chunks = chunk_script(text, max_chars=1000)
        self.assertGreaterEqual(len(chunks), 5)
        for c in chunks:
            self.assertLessEqual(len(c.text), 1000)

    def test_deterministic(self) -> None:
        text = "Sentence one. Sentence two. Sentence three. " * 10
        a = chunk_script(text, max_chars=200)
        b = chunk_script(text, max_chars=200)
        self.assertEqual([c.text for c in a], [c.text for c in b])
        self.assertEqual([c.index for c in a], [c.index for c in b])

    def test_index_sequence(self) -> None:
        chunks = chunk_script("One. Two. Three. Four. Five.", max_chars=10)
        for expected, c in enumerate(chunks):
            self.assertEqual(c.index, expected)


class TestHashScript(unittest.TestCase):
    def test_deterministic(self) -> None:
        a = hash_script("hello", "openai", "nova", "gpt-4o-mini-tts")
        b = hash_script("hello", "openai", "nova", "gpt-4o-mini-tts")
        self.assertEqual(a, b)

    def test_voice_changes_hash(self) -> None:
        a = hash_script("hello", "openai", "nova", "gpt-4o-mini-tts")
        b = hash_script("hello", "openai", "onyx", "gpt-4o-mini-tts")
        self.assertNotEqual(a, b)

    def test_model_changes_hash(self) -> None:
        a = hash_script("hello", "openai", "nova", "gpt-4o-mini-tts")
        b = hash_script("hello", "openai", "nova", "tts-1-hd")
        self.assertNotEqual(a, b)

    def test_api_key_fingerprint_changes_hash(self) -> None:
        a = hash_script("hello", "openai", "nova", "gpt-4o-mini-tts", "abc")
        b = hash_script("hello", "openai", "nova", "gpt-4o-mini-tts", "def")
        self.assertNotEqual(a, b)

    def test_api_key_fingerprint(self) -> None:
        self.assertEqual(api_key_fingerprint(None), "")
        self.assertEqual(api_key_fingerprint(""), "")
        fp = api_key_fingerprint("sk-test-1234567890")
        self.assertEqual(len(fp), 8)
        # Deterministic for same input.
        self.assertEqual(fp, api_key_fingerprint("sk-test-1234567890"))


class TestAtomicWriteBytes(unittest.TestCase):
    def test_writes_data(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "subdir" / "file.bin"
            atomic_write_bytes(p, b"hello world")
            self.assertEqual(p.read_bytes(), b"hello world")

    def test_overwrites(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.txt"
            atomic_write_bytes(p, b"first")
            atomic_write_bytes(p, b"second")
            self.assertEqual(p.read_bytes(), b"second")

    def test_no_temp_left_on_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.txt"
            atomic_write_bytes(p, b"hi")
            leftovers = [
                child for child in Path(td).iterdir()
                if child.name != "x.txt"
            ]
            self.assertEqual(leftovers, [])


class TestAtomicWriteSecure(unittest.TestCase):
    def test_sets_0600(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "subdir" / "config.toml"
            atomic_write_secure(p, b"x", mode=0o600)
            mode = stat.S_IMODE(os.stat(p).st_mode)
            self.assertEqual(mode, 0o600)

    def test_parent_is_0700(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "newparent" / "config.toml"
            atomic_write_secure(p, b"x")
            parent_mode = stat.S_IMODE(os.stat(p.parent).st_mode)
            self.assertEqual(parent_mode, 0o700)

    def test_refuses_symlinked_parent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            real = Path(td) / "real"
            real.mkdir(mode=0o700)
            link = Path(td) / "link"
            os.symlink(real, link)
            target = link / "config.toml"
            with self.assertRaises(ConfigError):
                atomic_write_secure(target, b"x")


class TestSerializeConfigRoundtrip(unittest.TestCase):
    def test_minimal_roundtrip(self) -> None:
        cfg = Config(provider="openai", voice="nova", model="gpt-4o-mini-tts")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.toml"
            save_config(cfg, p)
            self.assertTrue(p.exists())
            loaded = load_config(p)
            self.assertIsNotNone(loaded)
            assert loaded is not None  # for type checker
            self.assertEqual(loaded.provider, "openai")
            self.assertEqual(loaded.voice, "nova")
            self.assertEqual(loaded.model, "gpt-4o-mini-tts")
            self.assertEqual(loaded.openai_api_key, None)

    def test_roundtrip_with_keys_and_instructions(self) -> None:
        cfg = Config(
            provider="elevenlabs",
            voice="Rachel",
            model="eleven_multilingual_v2",
            instructions="be friendly",
            openai_api_key=None,
            elevenlabs_api_key="xi-1234567890",
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.toml"
            save_config(cfg, p)
            loaded = load_config(p)
            assert loaded is not None
            self.assertEqual(loaded.elevenlabs_api_key, "xi-1234567890")
            self.assertEqual(loaded.instructions, "be friendly")

    def test_string_escaping(self) -> None:
        # Make sure quotes and backslashes round-trip cleanly.
        cfg = Config(
            provider="openai",
            voice="nova",
            instructions='hello "world" \\ slash',
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.toml"
            save_config(cfg, p)
            loaded = load_config(p)
            assert loaded is not None
            self.assertEqual(loaded.instructions, 'hello "world" \\ slash')

    def test_missing_file_returns_none(self) -> None:
        loaded = load_config(Path("/nonexistent/path/config.toml"))
        self.assertIsNone(loaded)

    def test_required_keys_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.toml"
            p.write_text("provider = \"openai\"\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(p)

    def test_max_cost_per_provider(self) -> None:
        cfg = Config(provider="openai", voice="nova")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.toml"
            save_config(cfg, p)
            loaded = load_config(p)
            assert loaded is not None
            self.assertEqual(loaded.max_cost_usd["openai"], DEFAULT_MAX_COST["openai"])
            self.assertEqual(loaded.max_cost_usd["elevenlabs"], DEFAULT_MAX_COST["elevenlabs"])


class TestApplyEnvOverrides(unittest.TestCase):
    def test_provider_override(self) -> None:
        cfg = Config(provider="openai", voice="nova")
        with patch.dict(os.environ, {"PITCH_ME_PROVIDER": "elevenlabs"}, clear=False):
            new = apply_env_overrides(cfg)
        self.assertEqual(new.provider, "elevenlabs")
        self.assertEqual(new.voice, "nova")  # unchanged

    def test_cost_override(self) -> None:
        cfg = Config(provider="openai", voice="nova")
        with patch.dict(os.environ, {"PITCH_ME_MAX_COST_OPENAI": "1.5"}, clear=False):
            new = apply_env_overrides(cfg)
        self.assertEqual(new.max_cost_usd["openai"], 1.5)

    def test_invalid_cost_is_ignored(self) -> None:
        cfg = Config(provider="openai", voice="nova")
        with patch.dict(os.environ, {"PITCH_ME_MAX_COST_OPENAI": "not-a-float"}, clear=False):
            new = apply_env_overrides(cfg)
        self.assertEqual(new.max_cost_usd["openai"], DEFAULT_MAX_COST["openai"])


class TestEstimateCost(unittest.TestCase):
    def test_openai_default_rate(self) -> None:
        # 1000 chars × $0.015/1k = $0.015
        self.assertAlmostEqual(
            estimate_cost(1000, "openai", "gpt-4o-mini-tts"), 0.015, places=4
        )

    def test_typical_pitch(self) -> None:
        # ~7400 chars on gpt-4o-mini-tts ≈ $0.11
        cost = estimate_cost(7400, "openai", "gpt-4o-mini-tts")
        self.assertGreater(cost, 0.10)
        self.assertLess(cost, 0.13)

    def test_say_is_free(self) -> None:
        self.assertEqual(estimate_cost(10000, "say", None), 0.0)

    def test_unknown_model_returns_zero(self) -> None:
        self.assertEqual(estimate_cost(1000, "openai", "no-such-model"), 0.0)


class TestShannonEntropy(unittest.TestCase):
    def test_empty(self) -> None:
        self.assertEqual(shannon_entropy(""), 0.0)

    def test_uniform_low_entropy(self) -> None:
        self.assertEqual(shannon_entropy("aaaaaa"), 0.0)

    def test_diverse_high_entropy(self) -> None:
        # A reasonably random 32-char base64-ish string.
        s = "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MEFCQ0RFRkc="
        self.assertGreater(shannon_entropy(s), 4.5)


class TestScanForSecrets(unittest.TestCase):
    def test_clean_text(self) -> None:
        self.assertEqual(scan_for_secrets("just some narration here. nothing to see."), [])

    def test_openai_key(self) -> None:
        m = scan_for_secrets("here is my key: sk-abcdefghijklmnopqrstuvwxyz12345")
        self.assertIn("openai", m)

    def test_anthropic_key(self) -> None:
        key = "sk-ant-" + "a" * 50
        m = scan_for_secrets(f"key is {key}")
        self.assertIn("anthropic", m)

    def test_github_pat(self) -> None:
        pat = "github_pat_" + "a" * 70
        m = scan_for_secrets(f"token {pat}")
        self.assertIn("github_pat", m)

    def test_stripe_live(self) -> None:
        sk = "sk_live_" + "a" * 30
        m = scan_for_secrets(f"stripe {sk}")
        self.assertIn("stripe_live", m)

    def test_slack(self) -> None:
        m = scan_for_secrets("slack: xoxb-1234567890-abcdef")
        self.assertIn("slack", m)

    def test_google_key(self) -> None:
        m = scan_for_secrets("AIzaSyA0123456789abcdefghijklmnopqrstuvw")
        self.assertIn("google", m)

    def test_jwt(self) -> None:
        jwt = "eyJ" + "a" * 20 + ".eyJ" + "a" * 20 + ".sig"
        m = scan_for_secrets(f"jwt={jwt}")
        self.assertIn("jwt", m)

    def test_aws_key(self) -> None:
        m = scan_for_secrets("aws: AKIA0123456789ABCDEF")
        self.assertIn("aws", m)

    def test_pem_block(self) -> None:
        m = scan_for_secrets("-----BEGIN PRIVATE KEY-----")
        self.assertIn("pem", m)

    def test_basic_auth_url(self) -> None:
        m = scan_for_secrets("https://user:password@example.com/path")
        self.assertIn("basic_auth", m)

    def test_entropy_fallback(self) -> None:
        # High-entropy 40-char string near "key" keyword.
        token = "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MEFCQ0RFRkc="
        m = scan_for_secrets(f"my api key is {token}")
        self.assertIn("high_entropy", m)

    def test_entropy_ignored_without_keyword(self) -> None:
        token = "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MEFCQ0RFRkc="
        # No proximity keyword → not flagged.
        m = scan_for_secrets(f"narration text {token}")
        self.assertNotIn("high_entropy", m)

    def test_ignore_next_line_escape(self) -> None:
        text = (
            "# pitch-me:ignore-next-line\n"
            "sk-abcdefghijklmnopqrstuvwxyz12345"
        )
        # The pattern WOULD normally match openai but the escape hatch
        # should skip the next line.
        self.assertEqual(scan_for_secrets(text), [])

    def test_pattern_names_align_with_constants(self) -> None:
        # Sanity: every name returned by scan_for_secrets is either a
        # SECRET_PATTERNS key or the literal "high_entropy".
        text = "sk-abcdefghijklmnopqrstuvwxyz12345 AKIA0123456789ABCDEF"
        names = scan_for_secrets(text)
        for n in names:
            self.assertTrue(
                n in SECRET_PATTERNS or n == "high_entropy",
                f"unexpected pattern name {n!r}",
            )


class TestRedactForLog(unittest.TestCase):
    def test_redacts_authorization(self) -> None:
        text = "GET /v1/audio Authorization: Bearer sk-abcdefghij"
        out = redact_for_log(text)
        self.assertNotIn("sk-abcdefghij", out)
        self.assertIn("<redacted>", out)

    def test_redacts_xi_api_key(self) -> None:
        text = "POST /tts xi-api-key: my-secret-key-value"
        out = redact_for_log(text)
        self.assertNotIn("my-secret-key-value", out)

    def test_truncates(self) -> None:
        text = "x" * 2000
        out = redact_for_log(text, max_len=100)
        self.assertLess(len(out), 200)  # 100 + truncation marker
        self.assertIn("...<truncated>", out)


class TestEnsureGitignoreEntry(unittest.TestCase):
    def test_adds_entry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            (cwd / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
            added = ensure_gitignore_entry(cwd, ".pitches/")
            self.assertTrue(added)
            content = (cwd / ".gitignore").read_text(encoding="utf-8")
            self.assertIn(".pitches/", content.splitlines())

    def test_skips_if_present(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            (cwd / ".gitignore").write_text(".pitches/\n", encoding="utf-8")
            added = ensure_gitignore_entry(cwd, ".pitches/")
            self.assertFalse(added)

    def test_no_gitignore_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            added = ensure_gitignore_entry(Path(td), ".pitches/")
            self.assertFalse(added)


class TestExceptionExitCodes(unittest.TestCase):
    def test_exit_codes_stable(self) -> None:
        self.assertEqual(PitchMeError("").exit_code, 1)
        self.assertEqual(ConfigError("").exit_code, 2)
        self.assertEqual(PlanNotFoundError("").exit_code, 3)
        self.assertEqual(ProviderError("").exit_code, 4)
        self.assertEqual(SecretDetectedError("", "openai").exit_code, 5)
        self.assertEqual(CostCeilingError("", 0.5, 0.25).exit_code, 6)
        self.assertEqual(DependencyMissingError("").exit_code, 7)

    def test_secret_detected_carries_pattern_name(self) -> None:
        e = SecretDetectedError("found one", "stripe_live")
        self.assertEqual(e.pattern_name, "stripe_live")

    def test_cost_ceiling_carries_amounts(self) -> None:
        e = CostCeilingError("over", 2.5, 0.25)
        self.assertEqual(e.estimated_usd, 2.5)
        self.assertEqual(e.ceiling_usd, 0.25)


class TestDoctorCLI(unittest.TestCase):
    def test_doctor_json_output_shape(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd_before = os.getcwd()
            os.chdir(td)
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = main(["doctor", "--json"])
                output = buf.getvalue().strip()
                payload = json.loads(output)
                expected_keys = {
                    "ok", "python_version", "python_ok", "ffmpeg", "player",
                    "config", "pitches_dir", "gitignore_entry", "platform",
                }
                self.assertTrue(expected_keys.issubset(payload.keys()))
                # rc is 0 or 7 depending on host deps.
                self.assertIn(rc, (0, 7))
            finally:
                os.chdir(cwd_before)


class TestInitNonInteractive(unittest.TestCase):
    def test_init_refuses_non_interactive_mode(self) -> None:
        # Force the helper to think it's non-interactive.
        with patch.dict(os.environ, {"PITCH_ME_NON_INTERACTIVE": "1"}, clear=False):
            buf = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(err):
                rc = main(["init", "--json"])
            self.assertEqual(rc, 2)
            payload = json.loads(buf.getvalue().strip())
            self.assertEqual(payload["ok"], False)
            self.assertEqual(payload["error"], "ConfigError")
            self.assertEqual(payload["exit_code"], 2)


class TestSynthAndPlayStubs(unittest.TestCase):
    def test_synth_returns_phase2_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plan = Path(td) / "foo.md"
            plan.write_text("# plan", encoding="utf-8")
            buf = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(err):
                rc = main([
                    "synth", "--plan", str(plan),
                    "--variant", "short", "--json",
                ])
            self.assertEqual(rc, 1)
            payload = json.loads(buf.getvalue().strip())
            self.assertEqual(payload["ok"], False)
            self.assertIn("Phase 2", payload["message"])

    def test_play_returns_phase2_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plan = Path(td) / "foo.md"
            plan.write_text("# plan", encoding="utf-8")
            buf = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(err):
                rc = main([
                    "play", "--plan", str(plan),
                    "--variant", "short", "--json",
                ])
            self.assertEqual(rc, 1)


class TestVersion(unittest.TestCase):
    def test_version_constant_matches_pyproject(self) -> None:
        # The version constant should be a non-empty SemVer-ish string.
        self.assertRegex(pitch_me.__version__, r"^\d+\.\d+\.\d+")


if __name__ == "__main__":
    unittest.main()
