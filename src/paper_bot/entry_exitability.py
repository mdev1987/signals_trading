"""Entry-time exitability gate decision logic.

Implements the preregistered gate from
``docs/ENTRY_EXITABILITY_GATE_PREREGISTRATION.txt`` (§4) as pure, testable
functions. No I/O, no quotes, no signing, no strategy behaviour — this module
only decides whether an otherwise-eligible candidate may enter.

The canonical decision uses **raw integer quote amounts**:

* numerator: the sell quote's SOL/WSOL output in lamports (route-level fees and
  price impact already reflected by the provider);
* denominator: the buy quote's SOL/WSOL input in lamports.

That is the quote-based round-trip exitability proxy from §4.2. It must not be
re-derived from the broker's fill model, which would subtract the fee and
slippage a second time.

Frozen values for the first experiment (written into the preregistration
manifest, §16):

* ``DUST_RATIO_MAX = 0.01`` — a full-position sell quote worth <= 1 % of the
  buy-side input value is "dust".
* ``MAX_PAIR_ELAPSED_MS = 3_000`` — the buy-to-sell quote pair may not exceed
  this; exactly 3,000 ms is accepted.

The paper gate fails closed on unavailable / stale / invalid outcomes; they are
never labelled ``REJECT_DUST`` or ``REJECT_NO_ROUTE``.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any

DUST_RATIO_MAX = 0.01
MAX_PAIR_ELAPSED_MS = 3_000

# Gate statuses (preregistration §4.3 / §8).
STATUS_PASS = "PASS"
STATUS_REJECT_DUST = "REJECT_DUST"
STATUS_REJECT_NO_ROUTE = "REJECT_NO_ROUTE"
STATUS_REJECT_QUOTE_UNAVAILABLE = "REJECT_QUOTE_UNAVAILABLE"
STATUS_REJECT_STALE = "REJECT_STALE"
STATUS_REJECT_INVALID = "REJECT_INVALID"

STATUSES = (
    STATUS_PASS,
    STATUS_REJECT_DUST,
    STATUS_REJECT_NO_ROUTE,
    STATUS_REJECT_QUOTE_UNAVAILABLE,
    STATUS_REJECT_STALE,
    STATUS_REJECT_INVALID,
)

# Quote outcomes that mean "the provider processed the request but there is no
# sell route for this exact amount". These are evidence about the token.
_NO_ROUTE_MARKERS = (
    "no route",
    "route not found",
    "could not find",
    "cannot find",
    "no swap",
    "no market",
)

# Outcomes that mean the response itself was unusable. These are *not* evidence
# that the pool is dead, but they also cannot be used to pass the gate.
_INVALID_REASONS = frozenset(
    {
        "quote json",
        "quote missing out amount",
        "quote zero out",
        "quote zero amount",
        "quote zero price",
        "invalid size",
        "invalid notional",
        "invalid fill price",
        "unexpected transaction",
        "quote bad request",
        "unknown decimals",
    }
)

# Everything else (timeout, transport, 429, 5xx, auth, unindexed pool, unknown
# provider error) is operational unavailability. It fails closed but is never
# counted as dust or no-route.
_UNAVAILABLE_REASONS = frozenset(
    {
        "quote timeout",
        "quote network",
        "quote rate limited",
        "quote server error",
        "quote auth",
        "quote not ready",
        "quote retry",
        "quote transient",
        "quote unavailable",
    }
)


def _norm(reason: str) -> str:
    """Lowercase and turn JSON/yaml-ish separators into spaces for matching."""
    return str(reason).lower().replace("_", " ").strip()


def min_output_amount_raw(payload: Any) -> int | None:
    """Extract the provider's minimum-output field, if it exposes one.

    Jupiter's ``/order`` response uses ``otherAmountThreshold`` for an ExactIn
    swap. Older or alternative providers may use a different key, so several
    documented spellings are accepted; an unparseable value is ignored rather
    than guessed.
    """
    if not isinstance(payload, dict):
        return None
    for key in (
        "otherAmountThreshold",
        "otherAmountThresholdRaw",
        "minOutAmount",
        "minimumOutputAmount",
    ):
        value = payload.get(key)
        if value is None:
            continue
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            continue
        if parsed > 0:
            return parsed
    return None


def status_for_quote_failure(reason: str | None) -> str:
    """Map a provider failure reason to a gate status.

    No-route is evidence about the token; invalid is evidence about the
    response; everything else is operational unavailability. The default is
    unavailability so an unknown provider error is never mislabelled as dust.
    """
    if reason is None:
        return STATUS_PASS
    key = _norm(reason)
    if any(marker in key for marker in _NO_ROUTE_MARKERS):
        return STATUS_REJECT_NO_ROUTE
    if key in _INVALID_REASONS:
        return STATUS_REJECT_INVALID
    if key in _UNAVAILABLE_REASONS:
        return STATUS_REJECT_QUOTE_UNAVAILABLE
    return STATUS_REJECT_QUOTE_UNAVAILABLE


@dataclass(frozen=True, slots=True)
class EntryExitabilityVerdict:
    """One candidate decision from the entry-time exitability gate."""

    status: str
    ratio: float | None = None
    dust_ratio_max: float = DUST_RATIO_MAX
    entry_cost_sol: float = 0.0
    size_tokens: float = 0.0
    exit_price_sol: float | None = None
    fee: float = 0.0
    slippage: float = 0.0
    pair_elapsed_ms: int = 0
    max_pair_elapsed_ms: int = MAX_PAIR_ELAPSED_MS
    quote_failed_reason: str | None = None
    detail: str | None = None
    # Quote-based (Stage A) evidence. ``ratio`` is the expected output ratio;
    # ``ratio_conservative`` uses the minimum-output field when the provider
    # supplied one. Both are for reporting; the decision is integer-safe.
    buy_status: str | None = None
    sell_status: str | None = None
    buy_in_raw: int | None = None
    sell_out_raw: int | None = None
    sell_min_out_raw: int | None = None
    ratio_conservative: float | None = None

    @property
    def rejected(self) -> bool:
        return self.status != STATUS_PASS


def _ratio(numerator: int | None, denominator: int | None) -> float | None:
    if numerator is None or denominator is None:
        return None
    if numerator < 0 or denominator <= 0:
        return None
    return numerator / denominator


def _dust_fraction(dust_ratio_max: float) -> Fraction:
    """Exact rational view of the configured threshold.

    ``Fraction(str(0.01))`` is ``1/100``. Converting through the decimal string
    avoids the binary-float representation of 0.01 leaking into the boundary
    comparison, so an exactly-1.00 % ratio is dust and 1.000…1 % passes.
    """
    value = Fraction(str(dust_ratio_max))
    if value <= 0:
        raise ValueError("dust_ratio_max must be positive")
    return value


def classify_quote_entry_exitability(
    *,
    buy_in_raw: int | None,
    sell_out_raw: int | None,
    sell_min_out_raw: int | None = None,
    dust_ratio_max: float = DUST_RATIO_MAX,
    pair_elapsed_ms: int = 0,
    max_pair_elapsed_ms: int = MAX_PAIR_ELAPSED_MS,
    buy_failed_reason: str | None = None,
    sell_failed_reason: str | None = None,
    quote_asset_mismatch: bool = False,
) -> EntryExitabilityVerdict:
    """Classify one entry attempt from raw buy/sell quote amounts.

    Ordered checks (preregistration §4.2–4.4):

    1. buy quote failure -> status by reason;
    2. sell quote failure -> status by reason;
    3. wrong asset / unit mismatch -> ``REJECT_INVALID``;
    4. negative or non-monotonic pair elapsed -> ``REJECT_STALE``;
    5. elapsed > ``max_pair_elapsed_ms`` -> ``REJECT_STALE``;
    6. missing / non-positive raw amounts -> ``REJECT_INVALID``;
    7. conservative ratio <= dust threshold -> ``REJECT_DUST``, else ``PASS``.

    The dust comparison is performed on integers:

    ``conservative_out * dust.denominator <= buy_in * dust.numerator``

    A missing quote is never treated as a zero-value exit.
    """
    expected_ratio = _ratio(sell_out_raw, buy_in_raw)
    conservative_raw = (
        sell_min_out_raw
        if sell_min_out_raw is not None and sell_min_out_raw > 0
        else sell_out_raw
    )
    conservative_ratio = _ratio(conservative_raw, buy_in_raw)

    base = dict(
        ratio=expected_ratio,
        dust_ratio_max=dust_ratio_max,
        pair_elapsed_ms=pair_elapsed_ms,
        max_pair_elapsed_ms=max_pair_elapsed_ms,
        buy_in_raw=buy_in_raw,
        sell_out_raw=sell_out_raw,
        sell_min_out_raw=sell_min_out_raw,
        ratio_conservative=conservative_ratio,
    )

    if buy_failed_reason is not None:
        return EntryExitabilityVerdict(
            status=status_for_quote_failure(buy_failed_reason),
            buy_status="failed",
            quote_failed_reason=buy_failed_reason,
            detail=f"buy_quote_failed_reason={buy_failed_reason}",
            **base,
        )
    if sell_failed_reason is not None:
        return EntryExitabilityVerdict(
            status=status_for_quote_failure(sell_failed_reason),
            buy_status="valid",
            sell_status="failed",
            quote_failed_reason=sell_failed_reason,
            detail=f"sell_quote_failed_reason={sell_failed_reason}",
            **base,
        )
    if quote_asset_mismatch:
        return EntryExitabilityVerdict(
            status=STATUS_REJECT_INVALID,
            buy_status="valid",
            sell_status="invalid",
            detail="quote_asset_mismatch",
            **base,
        )

    if pair_elapsed_ms < 0:
        return EntryExitabilityVerdict(
            status=STATUS_REJECT_STALE,
            buy_status="valid",
            sell_status="valid",
            detail=f"non_monotonic_pair_elapsed_ms={pair_elapsed_ms}",
            **base,
        )
    if pair_elapsed_ms > max_pair_elapsed_ms:
        return EntryExitabilityVerdict(
            status=STATUS_REJECT_STALE,
            buy_status="valid",
            sell_status="valid",
            detail=f"pair_elapsed_ms={pair_elapsed_ms};max={max_pair_elapsed_ms}",
            **base,
        )

    if (
        buy_in_raw is None
        or buy_in_raw <= 0
        or sell_out_raw is None
        or sell_out_raw <= 0
    ):
        return EntryExitabilityVerdict(
            status=STATUS_REJECT_INVALID,
            buy_status="valid",
            sell_status="valid",
            detail=(
                f"invalid_raw_amounts;buy_in_raw={buy_in_raw};"
                f"sell_out_raw={sell_out_raw}"
            ),
            **base,
        )

    dust = _dust_fraction(dust_ratio_max)
    assert conservative_raw is not None  # sell_out_raw > 0 above
    if conservative_raw * dust.denominator <= buy_in_raw * dust.numerator:
        status = STATUS_REJECT_DUST
    else:
        status = STATUS_PASS
    return EntryExitabilityVerdict(
        status=status,
        buy_status="valid",
        sell_status="valid",
        detail=(
            f"sell_out_raw={conservative_raw};buy_in_raw={buy_in_raw};"
            f"ratio_conservative={conservative_ratio!r};dust_max={dust_ratio_max}"
        ),
        **base,
    )


def classify_entry_exitability(
    *,
    ratio: float | None,
    dust_ratio_max: float = DUST_RATIO_MAX,
    entry_cost_sol: float = 0.0,
    size_tokens: float = 0.0,
    exit_price_sol: float | None = None,
    fee: float = 0.0,
    slippage: float = 0.0,
    quote_failed_reason: str | None = None,
    pair_elapsed_ms: int = 0,
    max_pair_elapsed_ms: int = MAX_PAIR_ELAPSED_MS,
) -> EntryExitabilityVerdict:
    """Legacy float-ratio wrapper.

    Kept for the already-recorded gate tests and for callers that only have a
    normalised ratio. The live gate and Stage A capture use
    :func:`classify_quote_entry_exitability`, which decides on raw integers.
    """
    base = dict(
        dust_ratio_max=dust_ratio_max,
        entry_cost_sol=entry_cost_sol,
        size_tokens=size_tokens,
        exit_price_sol=exit_price_sol,
        fee=fee,
        slippage=slippage,
        pair_elapsed_ms=pair_elapsed_ms,
        max_pair_elapsed_ms=max_pair_elapsed_ms,
    )
    if quote_failed_reason is not None:
        return EntryExitabilityVerdict(
            status=status_for_quote_failure(quote_failed_reason),
            ratio=None,
            quote_failed_reason=quote_failed_reason,
            detail=f"quote_failed_reason={quote_failed_reason}",
            **base,
        )
    if pair_elapsed_ms < 0 or pair_elapsed_ms > max_pair_elapsed_ms:
        return EntryExitabilityVerdict(
            status=STATUS_REJECT_STALE,
            ratio=ratio,
            detail=f"pair_elapsed_ms={pair_elapsed_ms};max={max_pair_elapsed_ms}",
            **base,
        )
    if ratio is None:
        return EntryExitabilityVerdict(
            status=STATUS_REJECT_INVALID,
            ratio=None,
            detail="exit_ratio_unavailable",
            **base,
        )
    status = STATUS_REJECT_DUST if ratio <= dust_ratio_max else STATUS_PASS
    return EntryExitabilityVerdict(
        status=status,
        ratio=ratio,
        detail=f"exit_ratio={ratio:.9f};dust_max={dust_ratio_max:.4f}",
        **base,
    )


def entry_exitability_skip_reason(verdict: EntryExitabilityVerdict) -> str:
    """The engine's skip reason for a rejected verdict."""
    return f"entry_exitability_{verdict.status.lower()}"
