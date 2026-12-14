"""Tests for deploy/backup_runs.sh.

The backup is the only copy of the forward sample, and the archive sits in
`$HOME/backups` where a single mistake would put `.env` next to it. These pin
the two properties that matter: the archive contains `output/` and nothing
else, and an empty source is refused rather than kept as a valid-looking
backup.
"""

from __future__ import annotations

import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "deploy" / "backup_runs.sh"


class BackupScriptTests(unittest.TestCase):
    def _run(self, source: Path, dest: Path, *args: str) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "RUNS_DIR": str(source),
            "BACKUP_DIR": str(dest),
            "BACKUP_SSH_TARGET": "",
        }
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )

    def test_archive_contains_output_and_no_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "output"
            run_dir = source / "paper" / "runA"
            run_dir.mkdir(parents=True)
            (run_dir / "trades.jsonl").write_text('{"pnl_sol": 0.1}\n', encoding="utf-8")
            # A secret beside output/ must never enter the archive.
            (root / ".env").write_text("SOLANA_PRIVATE_KEY=secret\n", encoding="utf-8")
            dest = root / "backups"

            done = self._run(source, dest)
            self.assertEqual(done.returncode, 0, done.stderr)

            archives = sorted(dest.glob("runs-*.tar.gz"))
            self.assertEqual(len(archives), 1)
            with tarfile.open(archives[0]) as archive:
                names = archive.getnames()
            self.assertTrue(all(name == "output" or name.startswith("output/") for name in names))
            self.assertIn("output/paper/runA/trades.jsonl", names)
            self.assertFalse(any(".env" in name for name in names))
            self.assertEqual(archives[0].stat().st_mode & 0o777, 0o600)

    def test_empty_source_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "output"
            source.mkdir()
            dest = root / "backups"
            done = self._run(source, dest)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn("refusing", done.stderr)
            self.assertEqual(list(dest.glob("*.tar.gz")), [])

    def test_retention_keeps_the_newest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "output"
            (source / "run").mkdir(parents=True)
            (source / "run" / "state.json").write_text("{}\n", encoding="utf-8")
            dest = root / "backups"
            for keep in ("2", "1"):
                env = {
                    **os.environ,
                    "RUNS_DIR": str(source),
                    "BACKUP_DIR": str(dest),
                    "BACKUP_KEEP": keep,
                    "BACKUP_SSH_TARGET": "",
                }
                done = subprocess.run(
                    ["bash", str(SCRIPT)],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=60,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(len(list(dest.glob("runs-*.tar.gz"))), 1)


if __name__ == "__main__":
    unittest.main()
