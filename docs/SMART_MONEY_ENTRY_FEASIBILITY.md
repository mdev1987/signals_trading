# Smart-money entry — feasibility (direction B)

Status: **feasibility measured 2026-12-12. The obvious rule is dead; the only
live version moves the venue.** Research only: no lane, no run, no key spend.
This is the gate that `docs/NEXT_STAGE.md` direction B asked for before a
pipeline is built.

## 1. The hypothesis under test

`docs/NEXT_STAGE.md` B: replace "the first 0.5 SOL buy" with "a wallet with a
demonstrated record is buying", because entry features and exit rules are both
exhausted (`docs/ENTRY_FEATURE_SCREEN.md`, `docs/V9_PREREGISTRATION.md`,
`docs/V9_RATCHET_PREREGISTRATION.md`).

The concrete PIT question: **is the wallet that signs the migration's first
qualifying BUY print a CabalSpy-tracked KOL / smart-money / whale?**

If yes, the existing lane could gate on it with no new venue. If no, the whole
"first print" framing is wrong for smart money.

## 2. Data and method

* `src/smart_money_probe.py` replays the frozen v8 entry rule over a PumpAPI
  archive with the v9 replay and records `first_print_signer = txSigner` of the
  entry print. Every archive event carries `txSigner`, so this is the real buyer
  of the entry print, known at entry time — no look-ahead.
* Window: `2026-11-21 00–09` (the v9 local window), 50 bps/side.
* Signers labelled with CabalSpy `compare_wallets` (`kol`, `smart`, `whale`,
  period `30d`) and `lookup_wallet`. Demo tier (20 req/day, 5 rows), so the
  labelling was a one-shot spot check, not a census — but see §4, it is
  conclusive for this question.

## 3. Result

**Concentration (key-free).** 54 entries, all with a signer, **44 unique
signers**:

| top-k wallets | share of entries covered |
| ---: | ---: |
| 1 | 14.8 % |
| 5 | 27.8 % |
| 10 | 37.0 % |
| 25 | 64.8 % |
| 50 | 100 % |

So the first-print buyers are **not concentrated** — no handful of recurring
wallets. Repeat-wallet entries (13) actually did **worse** than one-off entries
(41): mean +3.1 % vs +6.7 %. Mere repetition is not the signal; the label would
have to carry the edge.

**Labels.** All 44 first-print signers returned **empty** across `kol`, `smart`
and `whale`. **0 of 44 first-print buyers are tracked wallets.**

This is not a demo artifact: in the same session a known KOL resolved
(`5ZuV8…` → "Doji", type `kol`) and a known smart wallet resolved
(`72NWWb…` → "smart273", type `smart`), while a first-print signer returned
`found: false`.

**Token-level coverage is real, but does not separate outcomes.** The tracked
wallets *do* trade these tokens — just not first:

| sample token | outcome | kol | smart | first tracked entry |
| --- | ---: | ---: | ---: | --- |
| `BQapuLwF…` | **+99 %** | 19 | 9 | smart @ 22:47:32 |
| `CcwepnZ7…` | +34 % | 0 | 1 | smart @ 10:11:53 |
| `4bjKmox3…` | **−43 %** | 4 | 7 | kol @ 03:21:29 |
| `CKEFkA5M…` | −28 % | 1 | 2 | smart @ 03:10:00 |

The −43 % loser had 4 KOL + 7 smart wallets, so end-state holder counts neither
separate winners from losers nor are PIT (they are counted today).

## 4. What this means

1. **The post-migration first print is a sniper/bot, never tracked smart
   money.** A CabalSpy gate on the v8 first-print entry cannot work: there is no
   tracked wallet to gate on (0/44).
2. **Tracked smart money acts earlier.** In the +99 % winner the first smart
   entry (`22:47:32`) was ~13 s *before* our post-migration entry
   (`22:47:45`) — i.e. on the Pump.fun bonding curve, before the migration. The
   signal, if real, is **pre-migration / early bonding-curve flow**, not the
   migration print.
3. That is a different venue and a different entry mechanism (bonding curve,
   not `pump-amm`), and it converges with the already-validated AVE hot-money
   continuation rule (`docs/AVE_HOT_MONEY_STRATEGY.md`: aggressive net buying on
   an already-liquid token, 5-minute exit, +47.7 % mean net out of sample).

## 5. Recommendation

* **Do not** build a CabalSpy gate on the first print — it is dead (0/44).
* The only viable smart-money expression is **pre-migration flow**, which is a
  new venue/strategy, not a v8 retune. If pursued, it should be its own
  pre-registration (`pump.fun` bonding-curve entry + CabalSpy `get_recent_trades`
  / `get_token_transactions` PIT filter), and the cheapest prior is probably to
  forward-test the existing AVE hot-money rule first, since it already encodes
  that thesis and needs no new on-chain pipeline.
* A free CabalSpy test key (1000 requests, no cost) is needed for any census
  beyond this spot check; `compare_wallets` labels up to 100 wallets per call, so
  a full window is ~1 call.

## 6. Reproduce

```bash
env PYTHONPATH=src .venv/bin/python src/smart_money_probe.py \
  --sources /mnt/HDD/PumpAPI_Replay_Zst/2026-11-21/{00,01,02,03,04,05,06,07,08,09}.jsonl.zst \
  --entry-slippage-bps 50 --exit-slippage-bps 50 \
  --out output/studies/smart_money_probe_2026-11-21
```

The probe spends zero CabalSpy credits; only the `compare_wallets` / `lookup_wallet`
step does, and only if run by hand.