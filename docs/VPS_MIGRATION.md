# Moving the lane to another VPS

The deployed lane is the oxmgr app `stream-migrate`, defined in
`oxfile.toml`. Nothing about it is tied to a particular host except three
things: the project directory, the gitignored secrets, and the paper run
directory that holds the sample.

`deploy/vps.sh` handles all three.

## What lives where

| item | tracked in git | how it moves |
|---|---|---|
| code, docs, `oxfile.toml`, `uv.lock` | yes | `git` / `deploy/vps.sh push` |
| `.env`, `config.ini`, `tg_session.session` | **no** (gitignored) | `deploy/vps.sh` secrets step (rsync over ssh) |
| `output/paper/stream_migrate_*` (the sample) | **no** (gitignored) | `deploy/vps.sh --run NAME` |
| `.venv` | **no** | rebuilt with `uv sync --frozen` |
| `replay/`, `*.jsonl.zst` | **no** | never copied |

Never commit `.env`, `config.ini` or `*.session`.

The local and host `.env` copies are not identical in practice: the host is
paper-only and carries no signer, while a workstation copy may have one. So
`push` **overwrites** the destination secrets and `pull` never overwrites the
local ones — it writes `.env.remote` and friends next to them, which are
gitignored. Diff the two by key name before deciding which side wins.

## Routine sync (same host)

```bash
./deploy/vps.sh push  mdev@82.152.197.69          # code + secrets + newest stream_migrate run
./deploy/vps.sh push  mdev@82.152.197.69 --paper  # same, but no signer / live opt-in on the host
./deploy/vps.sh pull  mdev@82.152.197.69          # bring the sample back as a local backup
./deploy/vps.sh pull  mdev@82.152.197.69 --no-secrets --no-code  # sample only
./deploy/vps.sh push  mdev@82.152.197.69 --dry-run               # show what would change
```

`pull` asks the host which `stream_migrate_*` run is newest, so it works on a
fresh workstation with no local run directory.

`push` copies only files that git tracks, so it cannot resurrect a deleted
`.venv` or drag `replay/` across. `--delete` prunes files on the destination
that no longer exist here; leave it off unless you mean it.

`pull` is the backup path: it copies the tracked files back and the newest
paper run directory into `output/paper/`.

## Move to a new VPS

### 1. Prerequisites on the new host

Ubuntu/Debian, ssh access for the deploy user, and `sudo` for the one-time
system bits. You do **not** need to install `uv`, Python packages or `oxmgr`
by hand: `deploy/bootstrap.sh` installs `uv` and builds the venv, and `migrate`
can ship the `oxmgr` binary for it.

`oxmgr` is not in apt — it is a single static binary. Copy it from the host
that already runs the lane:

```bash
scp mdev@OLD_HOST:/usr/bin/oxmgr /tmp/oxmgr
```

If the new host will not have passwordless sudo, the daemon still runs for the
session but will not come back after a reboot; fix later with
`sudo oxmgr service install`.

### 2. One command

```bash
./deploy/vps.sh migrate mdev@NEW_HOST \
    --remote-dir /home/mdev/Programming/signals_trading \
    --run stream_migrate_v8_firstprint05_20261206 \
    --oxmgr-bin /tmp/oxmgr \
    --paper
```

It pushes tracked files + secrets + that run directory, then runs
`deploy/bootstrap.sh` on the host: installs `uv`, installs `oxmgr` from the
shipped binary, `uv sync --frozen`, rewrites the absolute paths in `oxfile.toml`
to `--remote-dir` (they are the only host-specific values in that file),
installs the daemon service, and runs `oxmgr apply oxfile.toml`.

`--paper` rewrites the copied `.env` so `SOLANA_PRIVATE_KEY` is empty and
`LIVE_TRADING_ENABLED=0`, then verifies both before continuing. Use it for a
research host: the lane is paper-only anyway, and it means an unattended
restart still cannot trade.

To re-run only the host setup on a host that already has the project:

```bash
./deploy/vps.sh bootstrap mdev@HOST            # code stays as it is
./deploy/vps.sh bootstrap mdev@HOST --paper    # also neutralise the signer
```

### 3. Stop the old host first

Two processes must never point at the same run directory, and two lanes trading
the same signal would double the sample. Before the new host goes live:

```bash
ssh mdev@OLD_HOST 'cd /home/mdev/Programming/signals_trading && oxmgr stop stream-migrate'
```

`oxmgr stop` sends SIGTERM: the lane persists `state.json` and writes a final
summary, and never force-closes an open position. Check `open 0` in the old
summary before moving on; if a position is open, wait for its 30 s horizon.

### 4. Verify

```bash
ssh mdev@NEW_HOST 'cd /home/mdev/Programming/signals_trading && oxmgr list | grep stream-migrate'
```

Then check, in order:

1. `oxmgr list` shows `running`, restarts `0`.
2. The log shows `connected to wss://stream.pumpapi.io/`.
3. `output/paper/<run>/summary.json` `closed` matches the old host's count, so
   the sample resumed instead of starting fresh.
4. The startup Telegram message arrived (icon-led, with the v8 line
   `first ≥0.5 SOL`).
5. `summary.json` `config.min_first_print_sol == 0.5` and `mode == "paper"`.

If `closed` is 0, the run directory did not arrive or `oxfile.toml` points at a
different one — stop the app and fix the path before letting it run.

### 5. Backups

```bash
./deploy/vps.sh pull mdev@HOST --no-secrets      # sample -> local output/paper/
./deploy/vps.sh pack                             # tarball: tracked + secrets + newest run
```

`pack` writes `signals_trading_<UTC>.tar.zst` in the repo root. Unpack on a new
host and run the bootstrap steps above; the tarball contains the secrets, so
treat it as sensitive and delete it after use.

## Notes

- **Telegram** uses the bot token over HTTPS, so it works unchanged from any
  host. `tg_session.session` (Telethon) belongs to the retired channel lane;
  do not run two processes with the same session at once.
- **The replay data** is not part of the deployment and is not copied. Re-fetch
  it on the new host if you want to run studies there.
- **Clock**: the lane timestamps with the host clock and the feed is
  millisecond-sensitive. Enable NTP (`timedatectl set-ntp true`) on the new
  host before starting.
- **Disk**: the lane itself needs a few hundred MB; `output/` grows with the
  sample (the v8 run is a few MB). Keep at least 2 GB free for logs and
  restarts.
- **Do not** copy `.venv` between hosts; `uv sync --frozen` reproduces it from
  `uv.lock` and the Python version in `pyproject.toml`.
