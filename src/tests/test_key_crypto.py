"""Tests for the encrypted-at-rest taker key.

Pins the round trip, the wrong-password failure, and that live config loads a
decrypted envelope without ever writing the plain key anywhere.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from key_crypto import (  # noqa: E402
    ENV_ENC,
    ENV_PASSWORD,
    ENV_PLAIN,
    KeyCryptoError,
    decrypt_private_key,
    encrypt_private_key,
    resolve_private_key,
)
from paper_bot.execution import (  # noqa: E402
    LiveExecutionError,
    live_config_from_env,
)

KEY = "5" + "A" * 86  # a base58-shaped string; these tests never touch Solana
PASSWORD = "correct horse battery"


class RoundTripTests(unittest.TestCase):
    def test_encrypt_then_decrypt(self) -> None:
        envelope = encrypt_private_key(KEY, PASSWORD)
        self.assertTrue(envelope.startswith("v1:"))
        self.assertNotIn(KEY, envelope)
        self.assertEqual(decrypt_private_key(envelope, PASSWORD), KEY)

    def test_wrong_password_fails(self) -> None:
        envelope = encrypt_private_key(KEY, PASSWORD)
        with self.assertRaises(KeyCryptoError):
            decrypt_private_key(envelope, PASSWORD + "x")

    def test_short_password_refused(self) -> None:
        with self.assertRaises(KeyCryptoError):
            encrypt_private_key(KEY, "short")

    def test_malformed_envelope_refused(self) -> None:
        for bad in ("", "nope", "v2:a:b", "v1:notbase64!!:x"):
            with self.assertRaises(KeyCryptoError):
                decrypt_private_key(bad, PASSWORD)

    def test_fresh_salt_per_encryption(self) -> None:
        a = encrypt_private_key(KEY, PASSWORD)
        b = encrypt_private_key(KEY, PASSWORD)
        self.assertNotEqual(a, b)


class ResolvePrivateKeyTests(unittest.TestCase):
    def test_plain_key_wins(self) -> None:
        env = {ENV_PLAIN: KEY, ENV_ENC: encrypt_private_key(KEY, PASSWORD)}
        self.assertEqual(resolve_private_key(env), KEY)

    def test_envelope_uses_the_supplied_password(self) -> None:
        env = {
            ENV_ENC: encrypt_private_key(KEY, PASSWORD),
            ENV_PASSWORD: PASSWORD,
        }
        self.assertEqual(resolve_private_key(env), KEY)

    def test_no_key_configured_is_empty(self) -> None:
        self.assertEqual(resolve_private_key({}), "")

    def test_envelope_without_a_terminal_fails_closed(self) -> None:
        env = {ENV_ENC: encrypt_private_key(KEY, PASSWORD)}
        with mock.patch("key_crypto.sys.stdin") as stdin:
            stdin.isatty.return_value = False
            with self.assertRaises(KeyCryptoError):
                resolve_private_key(env)


class LiveConfigLoadsEncryptedKeyTests(unittest.TestCase):
    def _env(self, **overrides) -> dict[str, str]:
        env = {
            "LIVE_TRADING_ENABLED": "1",
            ENV_ENC: encrypt_private_key(KEY, PASSWORD),
            ENV_PASSWORD: PASSWORD,
        }
        env.update(overrides)
        return env

    def test_live_config_decrypts_the_envelope(self) -> None:
        config = live_config_from_env(
            self._env(), enabled=True, slippage_bps=50, max_notional_sol=0.02
        )
        self.assertTrue(config.enabled)
        self.assertEqual(config.private_key, KEY)

    def test_disabled_does_not_prompt_or_decrypt(self) -> None:
        env = self._env(LIVE_TRADING_ENABLED="0")
        config = live_config_from_env(
            env, enabled=True, slippage_bps=50, max_notional_sol=0.02
        )
        self.assertFalse(config.enabled)
        self.assertEqual(config.private_key, "")

    def test_bad_password_raises_a_live_error(self) -> None:
        env = self._env(**{ENV_PASSWORD: "wrong-password-here"})
        with self.assertRaises(LiveExecutionError) as raised:
            live_config_from_env(
                env, enabled=True, slippage_bps=50, max_notional_sol=0.02
            )
        self.assertIn("live_key_unlock_failed", str(raised.exception))

    def test_unexpected_unlock_failure_raises_a_live_error(self) -> None:
        env = self._env()
        with mock.patch(
            "key_crypto.resolve_private_key",
            side_effect=RuntimeError("crypto backend exploded"),
        ):
            with self.assertRaises(LiveExecutionError) as raised:
                live_config_from_env(
                    env, enabled=True, slippage_bps=50, max_notional_sol=0.02
                )
        self.assertIn("live_key_unlock_failed", str(raised.exception))
        self.assertIn("crypto backend exploded", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
