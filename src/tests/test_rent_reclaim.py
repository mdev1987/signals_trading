"""Tests for the ATA rent-reclaim builder and CLI plan.

The close transaction is pinned to a known ATA vector so a wrong derivation or
a wrong instruction discriminant cannot pass. The CLI is exercised in dry run
only; no test signs or broadcasts.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from rent_reclaim import (  # noqa: E402
    ATA_RENT_SOL,
    CLOSE_ACCOUNT_INSTRUCTION,
    TOKEN_PROGRAM_ID,
    build_close_transaction,
    close_account_instruction,
    derive_ata,
    plan_reclaim,
)
from reclaim_ata_rent import collect_mints, main, read_env  # noqa: E402

SEED = bytes([7]) * 32
MINT = "4fPwnFyizRFxPnccWj1vG5Lvs2MVoonzAYvuemd1pump"
# Derived from Keypair.from_seed(SEED).pubkey() and MINT by the ATA program.
OWNER = "GmaDrppBC7P5ARKV8g3djiwP89vz1jLK23V2GBjuAEGB"
ATA = "2K6c6SsGCrNH4GKgzyEn7ArHv8YtNipBt8qbb24yBuxg"


class DeriveTests(unittest.TestCase):
    def test_ata_matches_the_known_vector(self) -> None:
        from solders.keypair import Keypair
        from solders.pubkey import Pubkey

        owner = Keypair.from_seed(SEED).pubkey()
        self.assertEqual(str(owner), OWNER)
        self.assertEqual(str(derive_ata(owner, Pubkey.from_string(MINT))), ATA)

    def test_close_instruction_is_token_program_index_nine(self) -> None:
        from solders.pubkey import Pubkey

        owner = Pubkey.from_string(OWNER)
        instruction = close_account_instruction(owner, Pubkey.from_string(MINT))
        self.assertEqual(str(instruction.program_id), TOKEN_PROGRAM_ID)
        self.assertEqual(bytes(instruction.data), bytes([CLOSE_ACCOUNT_INSTRUCTION]))
        self.assertEqual(len(instruction.accounts), 3)
        self.assertEqual(str(instruction.accounts[0].pubkey), ATA)
        self.assertTrue(instruction.accounts[0].is_writable)
        self.assertTrue(instruction.accounts[2].is_signer)


class BuildTests(unittest.TestCase):
    def test_transaction_compiles_one_signed_close(self) -> None:
        from solders.hash import Hash
        from solders.keypair import Keypair
        from solders.pubkey import Pubkey
        from solders.transaction import VersionedTransaction

        signer = Keypair.from_seed(SEED)
        tx = build_close_transaction(
            signer, Pubkey.from_string(MINT), Hash.default()
        )
        raw = bytes(tx)
        parsed = VersionedTransaction.from_bytes(raw)
        self.assertEqual(len(parsed.message.instructions), 1)
        self.assertEqual(len(parsed.signatures), 1)
        compiled = parsed.message.instructions[0]
        program = parsed.message.account_keys[compiled.program_id_index]
        self.assertEqual(str(program), TOKEN_PROGRAM_ID)
        accounts = [str(parsed.message.account_keys[i]) for i in compiled.accounts]
        self.assertEqual(accounts[0], ATA)
        self.assertIn(OWNER, accounts)


class PlanTests(unittest.TestCase):
    def test_plan_deduplicates_and_prices_the_refund(self) -> None:
        from solders.pubkey import Pubkey

        plan = plan_reclaim(
            Pubkey.from_string(OWNER), [MINT, MINT, "  ", "So11111111111111111111111111111111111111112"]
        )
        self.assertEqual(plan["mints"], 2)
        self.assertEqual(plan["duplicates"], [MINT])
        self.assertAlmostEqual(
            plan["max_refund_sol"], 2 * ATA_RENT_SOL, places=9
        )
        self.assertEqual(plan["items"][0]["ata"], ATA)


class CliTests(unittest.TestCase):
    def test_dry_run_prints_the_plan_and_never_signs(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--owner", OWNER, "--mint", MINT])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("DRY RUN", text)
        self.assertIn(ATA, text)
        self.assertIn("No transaction was signed", text)

    def test_json_dry_run_is_machine_readable(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--owner", OWNER, "--mint", MINT, "--json"])
        self.assertEqual(code, 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(plan["mints"], 1)
        self.assertEqual(plan["owner"], OWNER)

    def test_no_mints_is_an_error(self) -> None:
        err = io.StringIO()
        from contextlib import redirect_stderr

        with redirect_stderr(err):
            code = main(["--owner", OWNER])
        self.assertEqual(code, 2)
        self.assertIn("no mints", err.getvalue())


class FileTests(unittest.TestCase):
    def test_collect_mints_reads_trades_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / "trades.jsonl").write_text(
                json.dumps({"mint": MINT}) + "\n" + '{"mint": "Second"}\n',
                encoding="utf-8",
            )
            self.assertEqual(
                collect_mints([run_dir], ["Third"]), ["Third", MINT, "Second"]
            )

    def test_read_env_strips_quotes_and_environment_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "A='one'\nB=\"two\"\nC=file\n", encoding="utf-8"
            )
            old = os.environ.get("C")
            os.environ["C"] = "env"
            try:
                env = read_env(path)
            finally:
                if old is None:
                    os.environ.pop("C", None)
                else:
                    os.environ["C"] = old
        self.assertEqual(env["A"], "one")
        self.assertEqual(env["B"], "two")
        self.assertEqual(env["C"], "env")


if __name__ == "__main__":
    unittest.main()


class _FakeExecutor:
    """A real executor with the key and RPC swapped for test doubles."""

    @staticmethod
    def build(signer):
        from paper_bot.execution import LiveExecutionConfig, LiveSolanaExecutor

        executor = LiveSolanaExecutor(LiveExecutionConfig())
        executor._key = lambda: (signer, str(signer.pubkey()))  # type: ignore[method-assign]
        return executor


class CloseTokenAccountTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_sends_the_pinned_instruction(self) -> None:
        import base64

        from solders.hash import Hash
        from solders.keypair import Keypair
        from solders.transaction import VersionedTransaction

        signer = Keypair.from_seed(SEED)
        executor = _FakeExecutor.build(signer)
        calls: list[tuple[str, list]] = []

        async def fake_rpc(method: str, params: list):
            calls.append((method, params))
            if method == "getLatestBlockhash":
                return {"value": {"blockhash": str(Hash.default())}}
            if method == "sendTransaction":
                return "TESTSIG"
            raise AssertionError(method)

        executor._rpc = fake_rpc  # type: ignore[method-assign]
        try:
            signature = await executor.close_token_account(MINT)
        finally:
            await executor.close()

        self.assertEqual(signature, "TESTSIG")
        self.assertEqual(
            [call[0] for call in calls], ["getLatestBlockhash", "sendTransaction"]
        )
        signed = calls[1][1][0]
        tx = VersionedTransaction.from_bytes(base64.b64decode(signed))
        compiled = tx.message.instructions[0]
        program = tx.message.account_keys[compiled.program_id_index]
        self.assertEqual(str(program), TOKEN_PROGRAM_ID)
        accounts = [str(tx.message.account_keys[i]) for i in compiled.accounts]
        self.assertEqual(accounts[0], ATA)
        self.assertEqual(bytes(compiled.data), bytes([CLOSE_ACCOUNT_INSTRUCTION]))


class CloseAndConfirmTests(unittest.IsolatedAsyncioTestCase):
    """The close path is idempotent, bounded and reports the real refund."""

    RENT_LAMPORTS = 2_039_280
    FEE_LAMPORTS = 5_000
    PRE_LAMPORTS = 5_000_000_000

    def _executor(self, signer, handler):
        executor = _FakeExecutor.build(signer)

        async def fake_rpc(method: str, params: list):
            return await handler(method, params)

        executor._rpc = fake_rpc  # type: ignore[method-assign]
        return executor

    async def test_closed_reports_fee_refund_and_net(self) -> None:
        from solders.hash import Hash
        from solders.keypair import Keypair

        signer = Keypair.from_seed(SEED)
        calls: list[str] = []
        delta = self.RENT_LAMPORTS - self.FEE_LAMPORTS

        async def handler(method: str, params: list):
            calls.append(method)
            if method == "getTokenAccountsByOwner":
                return {"value": []}
            if method == "getLatestBlockhash":
                return {"value": {"blockhash": str(Hash.default())}}
            if method == "sendTransaction":
                return "SIG"
            if method == "getSignatureStatuses":
                return {
                    "value": [
                        {
                            "confirmationStatus": "confirmed",
                            "slot": 42,
                            "err": None,
                        }
                    ]
                }
            if method == "getTransaction":
                return {
                    "meta": {
                        "err": None,
                        "fee": self.FEE_LAMPORTS,
                        "preBalances": [self.PRE_LAMPORTS],
                        "postBalances": [self.PRE_LAMPORTS + delta],
                    },
                    "transaction": {
                        "message": {"accountKeys": [{"pubkey": OWNER}]}
                    },
                }
            raise AssertionError(method)

        executor = self._executor(signer, handler)
        try:
            result = await executor.close_account_and_confirm(MINT, timeout_s=2.0)
        finally:
            await executor.close()

        self.assertEqual(result.state, "closed")
        self.assertEqual(result.signature, "SIG")
        self.assertEqual(result.slot, 42)
        self.assertAlmostEqual(result.fee_sol, 0.000005, places=9)
        self.assertAlmostEqual(result.refund_sol, ATA_RENT_SOL, places=9)
        self.assertAlmostEqual(
            result.net_sol, ATA_RENT_SOL - 0.000005, places=9
        )
        self.assertIn("sendTransaction", calls)

    async def test_non_empty_account_is_never_signed(self) -> None:
        from solders.keypair import Keypair

        signer = Keypair.from_seed(SEED)
        calls: list[str] = []

        async def handler(method: str, params: list):
            calls.append(method)
            if method == "getTokenAccountsByOwner":
                return {
                    "value": [
                        {
                            "account": {
                                "data": {
                                    "parsed": {
                                        "info": {
                                            "tokenAmount": {"amount": "7"}
                                        }
                                    }
                                }
                            }
                        }
                    ]
                }
            raise AssertionError(method)

        executor = self._executor(signer, handler)
        try:
            result = await executor.close_account_and_confirm(MINT, timeout_s=2.0)
        finally:
            await executor.close()

        self.assertEqual(result.state, "not_empty")
        self.assertNotIn("sendTransaction", calls)
        self.assertNotIn("getLatestBlockhash", calls)

    async def test_missing_account_is_already_closed(self) -> None:
        from paper_bot.execution import LiveExecutionError
        from solders.keypair import Keypair

        signer = Keypair.from_seed(SEED)

        async def handler(method: str, params: list):
            if method == "getTokenAccountsByOwner":
                return {"value": []}
            if method == "getLatestBlockhash":
                return {"value": {"blockhash": "11111111111111111111111111111111"}}
            if method == "sendTransaction":
                raise LiveExecutionError(
                    "live_rpc_error",
                    "Transaction simulation failed: could not find account",
                )
            raise AssertionError(method)

        executor = self._executor(signer, handler)
        try:
            result = await executor.close_account_and_confirm(MINT, timeout_s=2.0)
        finally:
            await executor.close()

        self.assertEqual(result.state, "already_closed")
        self.assertIsNone(result.signature)

    async def test_unconfirmed_is_reported_not_raised(self) -> None:
        from solders.hash import Hash
        from solders.keypair import Keypair

        signer = Keypair.from_seed(SEED)

        async def handler(method: str, params: list):
            if method == "getTokenAccountsByOwner":
                return {"value": []}
            if method == "getLatestBlockhash":
                return {"value": {"blockhash": str(Hash.default())}}
            if method == "sendTransaction":
                return "SIG"
            if method == "getSignatureStatuses":
                return {"value": [None]}
            raise AssertionError(method)

        executor = self._executor(signer, handler)
        try:
            result = await executor.close_account_and_confirm(
                MINT, timeout_s=1.0, poll_s=1.0
            )
        finally:
            await executor.close()

        self.assertEqual(result.state, "unconfirmed")
        self.assertEqual(result.signature, "SIG")


class ResultRowTests(unittest.TestCase):
    def test_event_labels_and_refund_known(self) -> None:
        from paper_bot.execution import CloseResult
        from reclaim_ata_rent import _result_row

        closed = _result_row(
            CloseResult(
                mint=MINT,
                state="closed",
                signature="SIG",
                fee_sol=0.000005,
                refund_sol=ATA_RENT_SOL,
                net_sol=ATA_RENT_SOL - 0.000005,
            )
        )
        self.assertEqual(closed["event"], "ata_closed")
        self.assertTrue(closed["refund_known"])
        for state, event in (
            ("already_closed", "ata_close_skipped"),
            ("not_empty", "ata_close_skipped"),
            ("failed", "ata_close_failed"),
            ("unconfirmed", "ata_close_unconfirmed"),
        ):
            row = _result_row(CloseResult(mint=MINT, state=state))
            self.assertEqual(row["event"], event)
            self.assertFalse(row["refund_known"])
