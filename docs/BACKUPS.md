# Backups of the run directories

The forward samples are the project's only evidence that cannot be recreated.
The code is on `main` and can be checked out; the replay can be re-fetched; the
run directories — `trades.jsonl`, `quotes.jsonl`, `state.json`, `summary.json`,
the filter logs — exist once. `output/` is gitignored and nothing else copies
it.

## Policy

A nightly tarball on the lane host, 14 kept, plus an off-host copy.

| what | where | kept |
| --- | --- | --- |
| nightly tarball | `<host>:$HOME/backups/signals_trading/runs-<UTC>.tar.gz` | 14 (≈ 2 weeks) |
| off-host copy | a machine that is not the lane host | manual / cron |

A tarball contains **`output/` only**. It never contains `.env`, the private
key, `config.ini`, Telethon sessions, the repository, `.venv` or replay data. A
backup that can leak the key is a worse failure than a lost sample, and the
repository is already on the remote anyway.

Same-disk backups survive an accidental `rm`, a bad deploy and a bad analysis
script. They do **not** survive disk or VM loss, which is why the off-host copy
is a separate step and not optional for a sample you would be sad to lose.

## The script

`deploy/backup_runs.sh`:

```bash
deploy/backup_runs.sh                 # archive output/, verify it, prune to BACKUP_KEEP
deploy/backup_runs.sh --dry-run       # size and destination, write nothing
deploy/backup_runs.sh --list          # local tarballs, newest first
deploy/backup_runs.sh --verify FILE   # list an archive's contents
```

Environment:

| variable | default | meaning |
| --- | --- | --- |
| `RUNS_DIR` | `<repo>/output` | source tree |
| `BACKUP_DIR` | `$HOME/backups/signals_trading` | destination |
| `BACKUP_KEEP` | `14` | tarballs retained |
| `BACKUP_SSH_TARGET` | unset | if set, `rsync` the finished tarball there |

Properties worth knowing:

- the archive is written to `runs-<UTC>.tar.gz.partial` and `tar -tzf` is run on
  it **before** it replaces anything; a failed run leaves the previous day's
  tarball untouched;
- `umask 077`, so the tarball is `0600` — it contains the whole trade history;
- it refuses to archive an empty `output/`;
- the lane appends while `tar` reads, so the last line of a `.jsonl` can be
  caught half-written. Every reader in the repo skips an unparsable line, and
  the next night's tarball has the complete one; this is a snapshot, not a
  consistent database dump;
- a non-zero exit means **no new backup was kept**.

## On the lane host

Installed once (the cron entry is not in the repository because it is host
state):

```cron
20 3 * * * cd /home/mdev/Programming/signals_trading && \
  ./deploy/backup_runs.sh >> /home/mdev/backups/signals_trading/cron.log 2>&1
```

Check it after the first night:

```bash
ssh mdev@HOST 'tail -3 ~/backups/signals_trading/cron.log; ./Programming/signals_trading/deploy/backup_runs.sh --list | head'
```

## Off-host copy

Pick one; they are not equivalent:

1. **Pull from the dev machine** (simplest, no inbound access to the host):

   ```bash
   rsync -az --partial mdev@HOST:backups/signals_trading/ ~/backups/signals_trading_vps/
   ```

   A local cron or a manual weekly pull. The tarballs are already pruned on the
   host, so this directory stays bounded.

2. **Push from the host**, if the dev machine accepts SSH from it (set
   `BACKUP_SSH_TARGET` in the host's environment/cron). Then one command does
   both steps.

3. **Object storage**, if one exists: `rclone copy`/`aws s3 cp` the finished
   tarball. Keep it in the same cron after `backup_runs.sh`, so a failed
   archive never reaches the bucket.

`deploy/vps.sh pull HOST --no-secrets --no-code` remains the way to bring a
run directory back as working files (not a tarball) after a migration.

## Restore

```bash
mkdir -p /tmp/restore && tar -xzf runs-<UTC>.tar.gz -C /tmp/restore
# restore one run directory only
rsync -a /tmp/restore/output/paper/<run>/ $REPO/output/paper/<run>/
```

Then follow the post-move checklist in [`VPS_MIGRATION.md`](VPS_MIGRATION.md):
`closed` in the restored `summary.json` must match the host's, and the lane
must log `resumed ... closed trades` rather than starting at zero.

## Current state (2026-12-14)

- Nightly tarball installed on the lane host: cron `20 3 * * *`, destination
  `$HOME/backups/signals_trading`, 14 retained. First archive
  `runs-20261214T170000Z.tar.gz` (1.2 MB, 51 entries) verified with `tar -tzf`.
- One off-host copy pulled to the dev machine at
  `~/backups/signals_trading_vps/runs-20261214T170000Z.tar.gz`. This was a
  manual `scp`; it is not a recurring job yet.
- The live key is not in these archives on purpose. Its custody is
  [`KEY_CUSTODY.md`](KEY_CUSTODY.md), a separate problem.

**Still missing:** a scheduled off-host copy. The manual pull above proves the
destination works; putting it on a local cron (option 1) is a one-line entry on
the dev machine, and it should be added before the sample matters more than a
lost day.
