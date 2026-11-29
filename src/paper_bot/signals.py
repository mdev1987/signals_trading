"""Signal parsing and the forward-test rule gate.

The regexes and address validation are vendored in :mod:`.signal_parser` so
this package runs on a VPS without the research scripts. They are copied from
the research pipeline and must stay in sync with it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import GateDecision, Signal
from .signal_parser import (
    classify_message,
    extract_address,
    infer_network,
    parse_scanner_card,
    parse_signal_message,
)

SUPPORTED_RULES = (
    "baseline",
    "hot_money_continuation",
    "max_pump_gt_1",
    "max_pump_gt_1_pre_ret_ge_6_3",
    "max_pump_gt_1_pre_ret_ge_6_3_ex_crowded",
    "max_pump_gt_1_pre_ret_ge_6_3_prompt",
    "max_pump_gt_1_pre_ret_ge_10",
    "max_pump_gt_1_pre_ret_ge_10_warm",
    "exclude_crowded_pre",
    "signers_5m_le_147",
    "smart_wallet_only",
    "scanner_pumpfun_amm",
    "scanner_pumpfun_amm_tp50",
    "scanner_pumpfun_amm_quote50",
    "scanner_pumpfun_amm_tp50_quote_guard",
    "scanner_pumpfun_amm_entry_exitability_v1",
)

# Human-readable descriptions used by the startup report and meta.json.
RULE_DESCRIPTIONS = {
    "baseline": "every confirmed BUY signal",
    "hot_money_continuation": (
        "net buying in the 60 s before the alert > 9.46 SOL and alert Total "
        "Buy > 3 SOL; drops late-in-the-run buys (pre_ret_15m > 2%) and "
        "crowded late chases (signers_5m > 147 or trades_5m > 611) when "
        "those live features are available; exit after 5 min"
    ),
    "max_pump_gt_1": "signal message says Max Pump > 1x",
    "max_pump_gt_1_pre_ret_ge_6_3": (
        "Max Pump > 1x and pre-signal return >= 6.3 (a +630% run-up)"
    ),
    "max_pump_gt_1_pre_ret_ge_6_3_ex_crowded": (
        "Max Pump > 1x, pre-signal return >= 6.3 (+630%), and not a crowded "
        "late chase (research subset plus tail-risk overlay)"
    ),
    "max_pump_gt_1_pre_ret_ge_6_3_prompt": (
        "Max Pump > 1x, pre-signal return >= 6.3 (+630%), and the Telegram "
        "message reached the bot within 5 s (research entry timing)"
    ),
    "max_pump_gt_1_pre_ret_ge_10": (
        "Max Pump > 1x and pre-signal return >= 10 (+1000% run-up); drops the "
        "weak-momentum band that lost in every live run"
    ),
    "max_pump_gt_1_pre_ret_ge_10_warm": (
        "Max Pump > 1x, pre-signal return >= 10 (+1000%), and at least 10 min "
        "of observed market history so pre_ret is not understated"
    ),
    "exclude_crowded_pre": (
        "drop crowded late chases: signers_5m > 147, trades_5m > 611, "
        "pre_ret <= 7.02; plus the post-signal 5 s buy-share clause"
    ),
    "signers_5m_le_147": "at most 147 unique signers in the prior 5 minutes",
    "smart_wallet_only": "signal is Smart-wallet tagged, not KOL tagged",
    "scanner_pumpfun_amm": (
        "new Pumpfun AMM pool with 20k-100k USD launch liquidity; exit after "
        "5 min (scanner feed only)"
    ),
    "scanner_pumpfun_amm_tp50": (
        "same scanner entry as scanner_pumpfun_amm, but sell the whole "
        "position at +50% if that mark arrives before the 5 min deadline; "
        "otherwise exit at 5 min (pre-registered exit variant)"
    ),
    "scanner_pumpfun_amm_quote50": (
        "same scanner entry as scanner_pumpfun_amm, but sell the whole "
        "position if a full-size Jupiter sell quote returns less than 0.50x "
        "the entry cost; otherwise exit at 5 min (pre-registered exit "
        "variant)"
    ),
    "scanner_pumpfun_amm_tp50_quote_guard": (
        "same scanner entry as scanner_pumpfun_amm, with +50% take-profit "
        "confirmed by a full-size executable quote and a 0.50x quote guard "
        "probed every 15 s; fractional-route recovery on an unavailable "
        "full-size quote (pre-registered exit variant)"
    ),
    "scanner_pumpfun_amm_entry_exitability_v1": (
        "frozen scanner entry with a pre-entry full-position exitability gate: "
        "buy at the normal notional, sell-quote the exact buy-quote token amount, "
        "and reject when the net round-trip output is <= 1% of the buy input "
        "(pre-registered entry experiment, docs/ENTRY_EXITABILITY_GATE_PREREGISTRATION.txt)"
    ),
}

# Scanner-feed strategy (2026-11-22). On the four replay days with scanner
# history, fresh Pumpfun AMM pools were the only positive cohort. Priced the
# way the bot trades — first buy print at/after the card + 5 s, hard exit
# 5 min later — the band won 97.2% of 1,818 trades, median +22.0% (+44.6 SOL
# at 0.1 SOL). The earlier 20 s last-before mark (93.4%) is not the deployed
# convention and leaned on stale prints: 30% of those entries used a print
# more than 2 s old. Every other DEX and the sub-20k / over-100k liquidity
# bands were flat or negative. The win rate is implausibly high and is
# assumed to be a bundled-launch chart pump, and 16% of 5-minute exit prints
# are already over a minute stale, so this ships as a paper lane until it is
# validated forward. See docs/SCANNER_EVIDENCE.md.
SCANNER_RULE = "scanner_pumpfun_amm"
# Pre-registered exit variant: identical scanner entry, but the position is
# sold as soon as the mark reaches +50 %, with the same 5-minute deadline as
# the frozen rule. See docs/TP50_VARIANT.md. It is a separate lane (its own
# recovery snapshot) so its results can never be pooled with the frozen sample.
SCANNER_TP50_RULE = "scanner_pumpfun_amm_tp50"
# Pre-registered executable-exit variant: identical scanner entry, but the
# position is sold when a full-size Jupiter sell quote (the actual sale the
# broker would price) recovers less than half of the entry cost, instead of
# waiting for a low trade print. Same 5-minute fallback. See
# docs/QUOTE_GUARD_VARIANT.md. Its own recovery snapshot keeps the sample
# separate from both the frozen lane and tp50.
SCANNER_QUOTE_GUARD_RULE = "scanner_pumpfun_amm_quote50"
# Pre-registered combined variant (docs/QUOTE_GUARD_VARIANT.md, V2): the tp50
# exit plus the executable-exit guard, with the TP mark confirmed by a
# full-size sell quote. A mark is not a price at which the whole position can
# be sold, so a +50 % print only closes the position when the quote still
# recovers at least the entry cost. When the full-size route disappears, the
# guard walks the normal exit-fraction ladder instead of waiting blind. Its own
# recovery snapshot keeps the sample separate from every other lane.
SCANNER_TP50_QUOTE_GUARD_RULE = "scanner_pumpfun_amm_tp50_quote_guard"
# Pre-registered entry experiment lane
# (docs/ENTRY_EXITABILITY_GATE_PREREGISTRATION.txt). Same scanner card entry
# and frozen exit policy as ``scanner_pumpfun_amm``; the single added decision
# is the pre-entry full-position exitability gate. Its own recovery snapshot
# keeps its sample separate from the frozen lane and every other lane.
SCANNER_ENTRY_EXITABILITY_V1_RULE = "scanner_pumpfun_amm_entry_exitability_v1"
# Frozen parameters for that lane. A different value is a new pre-registration,
# not a retune of this sample.
SCANNER_TP50_QUOTE_GUARD_TP_PCT = 0.50
SCANNER_TP50_QUOTE_GUARD_RATIO = 0.50
SCANNER_TP50_QUOTE_GUARD_INTERVAL_MS = 15_000
SCANNER_TP_CONFIRM_MIN_RATIO = 1.00
SCANNER_RULES = (
    SCANNER_RULE,
    SCANNER_TP50_RULE,
    SCANNER_QUOTE_GUARD_RULE,
    SCANNER_TP50_QUOTE_GUARD_RULE,
    SCANNER_ENTRY_EXITABILITY_V1_RULE,
)
# Rules that may only run in paper mode. Live execution is refused for these
# even when the operator supplies the LIVE_TRADING_ENABLED opt-in, because the
# variant is still an experiment.
PAPER_ONLY_RULES = frozenset(
    {
        SCANNER_TP50_RULE,
        SCANNER_QUOTE_GUARD_RULE,
        SCANNER_TP50_QUOTE_GUARD_RULE,
        SCANNER_ENTRY_EXITABILITY_V1_RULE,
    }
)
SCANNER_ALLOWED_DEX = "Pumpfunamm"
SCANNER_MIN_LIQUIDITY_USD = 20_000.0
SCANNER_MAX_LIQUIDITY_USD = 100_000.0
SCANNER_MESSAGE_TYPE = "scanner_pool_launch"


def is_scanner_rule(rule: str) -> bool:
    """True for every lane that uses the scanner card entry gates."""
    return rule in SCANNER_RULES


def normalize_dex(value: object) -> str:
    """Canonical DEX label for the scanner gate and the replay comparison.

    The live card parser preserves the feed's spelling, while replay CSVs are
    hand-edited and may carry different casing or padding. Both paths must
    treat ``Pumpfunamm`` and ``pumpfunamm`` as the same venue; otherwise the
    "reproduced" backtest filters a different set of cards than the bot.
    """
    return str(value or "").strip().casefold()


MAX_PUMP_THRESHOLD = 1.0
PRE_RET_THRESHOLD = 6.3

# Deployed hot-money continuation thresholds from
# ``src/ave_hot_money_strategy.py``. The flow cutoff is the train-day q80,
# fitted once on Oct 3-5 2026; the other two are fixed round floors. Do not
# retune these on live data.
#
# In-sample variant note (2026-11-21, from the 8-day out-of-sample study, see
# output/backtest/ave_signals/patterns_5m_8d/rule_variants.md): on the new
# Nov 18-20 days the pre-30m-volume gate halved the mean return and the win
# rate (OOS mean +28.4% over +51.5% without it, PnL +1.6 vs +12.6 SOL), while
# it added nothing that later-in-the-run filters did not add. It is therefore
# not kept; the flow + total-buy gate is the OOS-validated core, with the
# pre_ret_15m dip overlay and anti-crowd overlays applied on top.
#
# Fill-realism warning (2026-11-22): those OOS numbers fill at the close of the
# latest completed 1-minute bar (median 30 s stale). Re-scored with the last
# real trade as the fill (``backtest_ave_signals.py --fill-source event``) the
# same rule goes from 52.5% / +48.2% mean to 36.4% / +2.0% mean at 5 minutes,
# and the dip overlay subset from 71.4% win to 32.7% win (mean -6.6%). The
# thresholds below are unchanged, but the rule is an unproven edge, not a
# validated one. See output/backtest/fill_model_realism.md.
DEFAULT_RULE = "hot_money_continuation"
HOT_MONEY_FLOW_1M_SOL = 9.456
HOT_MONEY_ALERT_TOTAL_BUY_SOL = 3.0
HOT_MONEY_DIP_PRE_RET_MAX = 2.0

# Live-derived thresholds (2026-11-17). Across 90 lane-A trades the pre_ret
# band below ~10 was the loss source in every run, and trades on tokens with
# less than ~10 min of observed history lost regardless of pre_ret (the live
# pre_ret proxy is understated when the observed window is short). See
# SIGNAL_PATTERN_REPORT.md 9.7 for the per-run breakdown.
MOMENTUM_PRE_RET_THRESHOLD = 10.0
MIN_OBSERVED_HISTORY_MIN = 10.0

# Research entry timing assumes the signal is actionable ~5 s after it was
# posted. Live Telegram delivery is frequently later than that (median ~16 s in
# the 2026-11-16 run), and late entries are the measured loss source, so the
# prompt variant only trades signals that arrived inside this window.
MAX_DELIVERY_LAG_MS = 5_000

# Pre-signal leaf of the research crowded late-chase rule.
CROWDED_PRE_SIGNERS_GT = 147
CROWDED_PRE_TRADES_GT = 611
CROWDED_PRE_RET_MAX = 7.02

# Anti-crowd overlays reused by hot_money_continuation: heavy pre-signal
# participation (many signers/trades in the prior 5 min) marks a late chase,
# not a continuation; they lost on OOS.
HOT_MONEY_SIGNERS_5M_MAX = CROWDED_PRE_SIGNERS_GT
HOT_MONEY_TRADES_5M_MAX = CROWDED_PRE_TRADES_GT

TICKER_RE = re.compile(r"\$([^\s(]+)")
PLATFORM_RE = re.compile(r"\(from ([^)]+)\)")

# Second clause of the research "exclude crowded late chase" rule. Despite the
# name, ``bs_0_5s`` is the buy-volume share over the first 5 seconds after the
# signal. Entry is never earlier than signal + 5 s, so both this and
# ``entry_delay_ms`` are known before a fill and can gate the entry.
CROWDED_POST_BS_MAX = 0.71
CROWDED_POST_PRE_RET_MAX = 7.10
CROWDED_POST_ENTRY_DELAY_MS_MAX = 6_147

# Rules that include the post-signal half of the crowded-chase filter. The
# engine must evaluate this at the entry trigger, after the first 5 s of
# trades are known.
POST_SIGNAL_CROWDED_RULES = frozenset(
    {
        "exclude_crowded_pre",
        "max_pump_gt_1_pre_ret_ge_6_3_ex_crowded",
    }
)


def post_signal_crowded(
    *,
    pre_ret: float | None,
    buy_volume_share: float | None,
    entry_delay_ms: int,
) -> bool:
    """Return whether the post-signal clause excludes this entry."""
    if pre_ret is None or buy_volume_share is None:
        return False
    return (
        buy_volume_share <= CROWDED_POST_BS_MAX
        and pre_ret <= CROWDED_POST_PRE_RET_MAX
        and entry_delay_ms <= CROWDED_POST_ENTRY_DELAY_MS_MAX
    )


@dataclass(slots=True)
class GateConfig:
    rule: str = DEFAULT_RULE
    allow_candidate_address: bool = False
    min_mc_usd: float | None = None
    max_mc_usd: float | None = None
    require_history: bool = False

    def __post_init__(self) -> None:
        if self.rule not in SUPPORTED_RULES:
            raise ValueError(
                f"Unsupported rule {self.rule!r}; choose from {SUPPORTED_RULES}"
            )


def parse_signal_text(
    message: str,
    *,
    signal_ts_ms: int,
    received_ts_ms: int,
    channel: str = "unknown",
    message_id: int | None = None,
) -> Signal:
    """Turn one Telegram message into a :class:`Signal`.

    The message is classified with the same conservative rules as
    ``extract_buy_signals.py``. A message without a valid address still
    produces a Signal with ``token_address == ""`` so the gate can record why
    it was skipped instead of silently dropping it.
    """
    card = parse_scanner_card(message)
    if card is not None:
        return _scanner_signal(
            card,
            message=message,
            signal_ts_ms=signal_ts_ms,
            received_ts_ms=received_ts_ms,
            channel=channel,
            message_id=message_id,
        )

    message_type, is_candidate, exclusion_reason = classify_message(message)
    address, address_type, method, status = extract_address(message)
    network = infer_network(message, address_type)
    features = parse_signal_message(message)
    if received_ts_ms > 0 and signal_ts_ms > 0:
        # Telegram delivery lag: how stale the signal already was when the bot
        # saw it. Recorded for every signal so the prompt-entry rule and the
        # post-hoc analysis use the same definition.
        features["delivery_lag_ms"] = max(0, received_ts_ms - signal_ts_ms)
    if exclusion_reason:
        features["exclusion_reason"] = exclusion_reason
    ticker_match = TICKER_RE.search(message)
    platform_match = PLATFORM_RE.search(message)
    if ticker_match:
        features["symbol"] = ticker_match.group(1).upper()
    if platform_match:
        features["platform"] = platform_match.group(1).strip()
    return Signal(
        token_address=address or "",
        signal_ts_ms=signal_ts_ms,
        received_ts_ms=received_ts_ms,
        channel=channel,
        message_id=message_id,
        message=message,
        network=network,
        address_status=status or "missing",
        address_type=address_type,
        address_extraction_method=method,
        message_type=message_type,
        is_buy_signal=bool(is_candidate and address),
        is_confirmed_buy_signal=bool(
            is_candidate and address and status == "confirmed"
        ),
        ticker=ticker_match.group(1).upper() if ticker_match else None,
        features=features,
    )


def _scanner_signal(
    card: dict[str, object],
    *,
    message: str,
    signal_ts_ms: int,
    received_ts_ms: int,
    channel: str,
    message_id: int | None,
) -> Signal:
    """Build a Signal from a scanner pool-launch card.

    The card is a launch notice, not a buy call, so it is only a candidate for
    the scanner rule. The address comes from the card's own ``CA:`` line
    because the security block lists several unrelated addresses.
    """
    features: dict[str, object] = {
        "dex": card.get("dex"),
        "liquidity_usd": card.get("liquidity_usd"),
        "mcap_usd": card.get("mcap_usd"),
        # The gate's market-cap bounds read ``mc_usd``; keep both names so a
        # scanner card is filtered by the same field the AVE feed populates.
        "mc_usd": card.get("mcap_usd"),
        "card_symbol": card.get("symbol"),
        # Notifications read ``features['symbol']``; without this a scanner
        # buy/sell renders as ``None`` even though the card prints a ticker.
        "symbol": card.get("symbol"),
    }
    if received_ts_ms > 0 and signal_ts_ms > 0:
        features["delivery_lag_ms"] = max(0, received_ts_ms - signal_ts_ms)
    address = str(card["token_address"])
    return Signal(
        token_address=address,
        signal_ts_ms=signal_ts_ms,
        received_ts_ms=received_ts_ms,
        channel=channel,
        message_id=message_id,
        message=message,
        network="solana",
        address_status="confirmed",
        address_type="mint",
        address_extraction_method="scanner_card_ca",
        message_type=SCANNER_MESSAGE_TYPE,
        is_buy_signal=True,
        is_confirmed_buy_signal=True,
        ticker=str(card["symbol"]) if card.get("symbol") else None,
        features=features,
    )


def _feature(signal: Signal, name: str) -> float | None:
    value = signal.features.get(name)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _crowded_pre(
    signers: float | None, trades: float | None, pre_ret: float | None
) -> bool:
    """Return whether the pre-signal features match the crowded-chase leaf."""
    return (
        signers is not None
        and trades is not None
        and pre_ret is not None
        and signers > CROWDED_PRE_SIGNERS_GT
        and trades > CROWDED_PRE_TRADES_GT
        and pre_ret <= CROWDED_PRE_RET_MAX
    )


def _rule_decision(signal: Signal, rule: str) -> tuple[bool, str | None]:
    """Evaluate one rule using only information available at signal time.

    ``exclude_crowded_pre`` and its combined variant also have a post-signal
    clause; the engine evaluates it at the entry trigger via
    :func:`post_signal_crowded`, once the first 5 seconds of trades and the
    actual entry delay are known.
    """
    if rule == "baseline":
        return True, None

    if rule == "hot_money_continuation":
        flow = _feature(signal, "hist_flow_1m_sol")
        total_buy = _feature(signal, "total_buy_sol")
        if flow is None:
            return False, "missing_feature:hist_flow_1m_sol"
        if total_buy is None:
            return False, "missing_feature:total_buy_sol"
        if flow <= HOT_MONEY_FLOW_1M_SOL:
            return False, "rule_flow_1m_lte_9_456"
        if total_buy <= HOT_MONEY_ALERT_TOTAL_BUY_SOL:
            return False, "rule_total_buy_lte_3"
        # Quality overlay, active only when the live feature is available:
        # buys still within 2% of the pre-run price won 67.6% on the
        # out-of-sample days (OOS median +9.2%), while buys that had already
        # moved the market 15 minutes out mostly lost. When the feature is
        # absent the gate passes, so stale/live data differences cannot
        # silently flip decisions.
        dip = _feature(signal, "hist_pre_ret_15m")
        if dip is not None and dip > HOT_MONEY_DIP_PRE_RET_MAX:
            return False, "rule_pre_ret_15m_gt_2"
        # Anti-crowd overlays: heavy pre-signal participation marks a late
        # chase, not a continuation. Reject when either signers or trades in
        # the prior 5 minutes exceed the research threshold, but only when the
        # feature is actually available.
        signers = _feature(signal, "hist_signers_5m")
        if signers is not None and signers > HOT_MONEY_SIGNERS_5M_MAX:
            return False, "rule_signers_5m_gt_147"
        trades = _feature(signal, "hist_trades_5m")
        if trades is not None and trades > HOT_MONEY_TRADES_5M_MAX:
            return False, "rule_trades_5m_gt_611"
        return True, None

    if rule in SCANNER_RULES:
        dex = signal.features.get("dex")
        if normalize_dex(dex) != normalize_dex(SCANNER_ALLOWED_DEX):
            return False, f"rule_dex_not_{SCANNER_ALLOWED_DEX.lower()}"
        liquidity = _feature(signal, "liquidity_usd")
        if liquidity is None:
            return False, "missing_feature:liquidity_usd"
        if liquidity < SCANNER_MIN_LIQUIDITY_USD:
            return False, "rule_liquidity_below_20000"
        if liquidity >= SCANNER_MAX_LIQUIDITY_USD:
            return False, "rule_liquidity_at_or_above_100000"
        return True, None

    if rule == "max_pump_gt_1":
        value = _feature(signal, "max_pump")
        if value is None:
            return False, "missing_feature:max_pump"
        passed = value > MAX_PUMP_THRESHOLD
        return passed, None if passed else "rule_max_pump_le_1"

    if rule in {
        "max_pump_gt_1_pre_ret_ge_6_3",
        "max_pump_gt_1_pre_ret_ge_6_3_ex_crowded",
        "max_pump_gt_1_pre_ret_ge_6_3_prompt",
    }:
        pump = _feature(signal, "max_pump")
        pre_ret = _feature(signal, "hist_pre_ret")
        signers = _feature(signal, "hist_signers_5m")
        trades = _feature(signal, "hist_trades_5m")
        if pump is None:
            return False, "missing_feature:max_pump"
        if pre_ret is None:
            return False, "missing_feature:hist_pre_ret"
        if pre_ret < PRE_RET_THRESHOLD or pump <= MAX_PUMP_THRESHOLD:
            return False, "rule_max_pump_or_pre_ret"
        if rule == "max_pump_gt_1_pre_ret_ge_6_3_ex_crowded":
            if signers is None or trades is None:
                return False, "missing_feature:hist_crowd"
            if _crowded_pre(signers, trades, pre_ret):
                return False, "rule_crowded_late_chase"
        if rule == "max_pump_gt_1_pre_ret_ge_6_3_prompt":
            lag = _feature(signal, "delivery_lag_ms")
            if lag is None:
                return False, "missing_feature:delivery_lag_ms"
            if lag > MAX_DELIVERY_LAG_MS:
                return False, "rule_delivery_lag_gt_5s"
        return True, None

    if rule in {
        "max_pump_gt_1_pre_ret_ge_10",
        "max_pump_gt_1_pre_ret_ge_10_warm",
    }:
        pump = _feature(signal, "max_pump")
        pre_ret = _feature(signal, "hist_pre_ret")
        if pump is None:
            return False, "missing_feature:max_pump"
        if pre_ret is None:
            return False, "missing_feature:hist_pre_ret"
        if pump <= MAX_PUMP_THRESHOLD:
            return False, "rule_max_pump_le_1"
        if pre_ret < MOMENTUM_PRE_RET_THRESHOLD:
            return False, "rule_pre_ret_lt_10"
        if rule == "max_pump_gt_1_pre_ret_ge_10_warm":
            age = _feature(signal, "hist_age_min")
            if age is None:
                return False, "missing_feature:hist_age_min"
            if age < MIN_OBSERVED_HISTORY_MIN:
                return False, "rule_history_too_young"
        return True, None

    if rule == "exclude_crowded_pre":
        signers = _feature(signal, "hist_signers_5m")
        trades = _feature(signal, "hist_trades_5m")
        pre_ret = _feature(signal, "hist_pre_ret")
        if signers is None or trades is None or pre_ret is None:
            return False, "missing_feature:hist_crowd"
        crowded = _crowded_pre(signers, trades, pre_ret)
        return (not crowded), "rule_crowded_late_chase" if crowded else None

    if rule == "signers_5m_le_147":
        signers = _feature(signal, "hist_signers_5m")
        if signers is None:
            return False, "missing_feature:hist_signers_5m"
        passed = signers <= CROWDED_PRE_SIGNERS_GT
        return passed, None if passed else "rule_signers_5m_gt_147"

    if rule == "smart_wallet_only":
        kol = _feature(signal, "wallet_kol")
        if kol is None:
            return False, "missing_feature:wallet_kol"
        passed = kol == 0
        return passed, None if passed else "rule_kol_signal"

    return False, f"unknown_rule:{rule}"


def evaluate_gate(signal: Signal, config: GateConfig) -> GateDecision:
    """Return whether a signal may open a paper position."""
    reasons: list[str] = []

    if signal.network != "solana":
        reasons.append(f"network_not_solana:{signal.network}")
    if not signal.token_address:
        reasons.append("missing_token_address")
    if not signal.is_buy_signal:
        reasons.append(f"not_buy_signal:{signal.message_type}")
    if signal.address_status != "confirmed" and not config.allow_candidate_address:
        reasons.append(f"unconfirmed_address:{signal.address_status}")

    mc = _feature(signal, "mc_usd")
    if config.min_mc_usd is not None and (mc is None or mc < config.min_mc_usd):
        reasons.append("mc_below_min")
    if config.max_mc_usd is not None and (mc is None or mc > config.max_mc_usd):
        reasons.append("mc_above_max")

    rule_ok, rule_reason = _rule_decision(signal, config.rule)
    if not rule_ok and rule_reason:
        reasons.append(rule_reason)

    if config.require_history and signal.features.get("hist_available") is False:
        reasons.append("missing_pre_signal_history")

    return GateDecision(
        allowed=not reasons,
        rule=config.rule,
        reasons=reasons,
        features=dict(signal.features),
    )
