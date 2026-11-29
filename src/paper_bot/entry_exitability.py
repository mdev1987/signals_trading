"""Entry-time exitability gate decision logic.

Implements the preregistered gate from
``docs/ENTRY_EXITABILITY_GATE_PREREGISTRATION.txt`` (§4) as pure, testable
functions. No I/O, no quotes, no signing, no strategy behaviour — this module
only decides, given an already-computed round-trip ratio and quote-failure
information, whether an otherwise-eligible candidate may enter.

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

# Quote outcomes that mean "the provider could not sell, or could not sell at
# all" and are therefore unliquiditable, as opposed to "the pool just quoted a
# small but usable amount" (which the dust ratio then classifies).
_NO_ROUTE_MARKERS = (
    "no route",
    "route not found",
    "could not find",
    "cannot find",
    "no swap",
    "no market",
)
_TRANSIENT_REASONS = frozenset(
    {
        "quote timeout",
        "quote network",
        "quote rate limited",
        "quote json",
        "quote not ready",
        "quote retry",
        "quote transient",
        "quote unavailable",
    }
)


def _norm(reason: str) -> str:
    """Lowercase and turn JSON/yaml-ish separators into spaces for matching."""
    return str(reason).lower().replace("_", " ").strip()


@dataclass(frozen=True, slots=True)
class EntryExitabilityVerdict:
    """One candidate decision from the entry-time exitability gate."""

    status: str
    ratio: float | None
    dust_ratio_max: float
    entry_cost_sol: float
    size_tokens: float
    exit_price_sol: float | None
    fee: float
    slippage: float
    pair_elapsed_ms: int
    max_pair_elapsed_ms: int
    quote_failed_reason: str | None = None
    detail: str | None = None

    @property
    def rejected(self) -> bool:
        return self.status != STATUS_PASS


def classify_entry_exitability(
    *,
    ratio: float | None,
    dust_ratio_max: float = 0.01,
    entry_cost_sol: float = 0.0,
    size_tokens: float = 0.0,
    exit_price_sol: float | None = None,
    fee: float = 0.0,
    slippage: float = 0.0,
    quote_failed_reason: str | None = None,
    pair_elapsed_ms: int = 0,
    max_pair_elapsed_ms: int = 3_000,
) -> EntryExitabilityVerdict:
    """Classify one entry attempt's full-position round-trip exitability.

    Ordered checks (preregistration §4.2–4.4):

    1. quote failure -> status by reason (no route vs unavailable vs invalid);
    2. stale pair -> ``REJECT_STALE`` (elapsed > ``max_pair_elapsed_ms``);
    3. un-evaluable ratio -> ``REJECT_INVALID`` (fail closed);
    4. dust -> ``REJECT_DUST`` when ``ratio <= dust_ratio_max``, else ``PASS``.

    A missing quote is never treated as a zero-value exit.
    """
    if quote_failed_reason is not None:
        key = _norm(quote_failed_reason)
        if any(marker in key for marker in _NO_ROUTE_MARKERS):
            status = STATUS_REJECT_NO_ROUTE
        elif key in _TRANSIENT_REASONS:
            status = STATUS_REJECT_QUOTE_UNAVAILABLE
        else:
            status = STATUS_REJECT_INVALID
        return EntryExitabilityVerdict(
            status=status,
            ratio=None,
            dust_ratio_max=dust_ratio_max,
            entry_cost_sol=entry_cost_sol,
            size_tokens=size_tokens,
            exit_price_sol=exit_price_sol,
            fee=fee,
            slippage=slippage,
            pair_elapsed_ms=pair_elapsed_ms,
            max_pair_elapsed_ms=max_pair_elapsed_ms,
            quote_failed_reason=quote_failed_reason,
            detail=f"quote_failed_reason={quote_failed_reason}",
        )

    if pair_elapsed_ms > max_pair_elapsed_ms:
        return EntryExitabilityVerdict(
            status=STATUS_REJECT_STALE,
            ratio=ratio,
            dust_ratio_max=dust_ratio_max,
            entry_cost_sol=entry_cost_sol,
            size_tokens=size_tokens,
            exit_price_sol=exit_price_sol,
            fee=fee,
            slippage=slippage,
            pair_elapsed_ms=pair_elapsed_ms,
            max_pair_elapsed_ms=max_pair_elapsed_ms,
            detail=(
                f"pair_elapsed_ms={pair_elapsed_ms};max={max_pair_elapsed_ms}"
            ),
        )

    if ratio is None:
        return EntryExitabilityVerdict(
            status=STATUS_REJECT_INVALID,
            ratio=None,
            dust_ratio_max=dust_ratio_max,
            entry_cost_sol=entry_cost_sol,
            size_tokens=size_tokens,
            exit_price_sol=exit_price_sol,
            fee=fee,
            slippage=slippage,
            pair_elapsed_ms=pair_elapsed_ms,
            max_pair_elapsed_ms=max_pair_elapsed_ms,
            detail="exit_ratio_unavailable",
        )

    if ratio <= dust_ratio_max:
        status = STATUS_REJECT_DUST
    else:
        status = STATUS_PASS
    return EntryExitabilityVerdict(
        status=status,
        ratio=ratio,
        dust_ratio_max=dust_ratio_max,
        entry_cost_sol=entry_cost_sol,
        size_tokens=size_tokens,
        exit_price_sol=exit_price_sol,
        fee=fee,
        slippage=slippage,
        pair_elapsed_ms=pair_elapsed_ms,
        max_pair_elapsed_ms=max_pair_elapsed_ms,
        detail=f"exit_ratio={ratio:.9f};dust_max={dust_ratio_max:.4f}",
    )


def entry_exitability_skip_reason(verdict: EntryExitabilityVerdict) -> str:
    """The engine's skip reason for a rejected verdict."""
    return f"entry_exitability_{verdict.status.lower()}"
