"""Arbitration: many alerts' claims on shared targets → one decision per target.

An output kind arbitrates its own claims (``BlockKind.arbitrate``, by default
``first_live_claim_wins``), so adding an output kind touches neither the engine nor other outputs.

The result maps a target to the winning claim, or to None (owned, nothing to show: turn it off).
A target missing from the result is left alone: only non-live alerts (log only, off) named it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from .model import Claim

Decision = Mapping[str, Claim | None]


def first_live_claim_wins(claims: Iterable[Claim]) -> dict[str, Claim | None]:
    """Only live alerts claim (a log-only alert never takes a target from a live one). Among the
    live claims on a target that have something to show, the alert first in the house list wins;
    a target live alerts own but none shows anything on is turned off."""
    decision: dict[str, Claim | None] = {}
    for claim in sorted(claims, key=lambda c: c.priority):
        if not claim.live:
            continue
        current = decision.get(claim.target)
        if current is None and claim.looks is not None:
            decision[claim.target] = claim
        else:
            decision.setdefault(claim.target, None)
    return decision
