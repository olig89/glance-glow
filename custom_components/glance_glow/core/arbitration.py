"""Arbitration: many alerts' claims on shared targets → one decision per target.

An output kind arbitrates its own claims (``BlockKind.arbitrate``, by default
``first_live_claim_wins``), so adding an output kind touches neither the engine nor other outputs.

The result maps a target to the winning claim (its ``looks`` None = show nothing), or to None
(turn it off). A target missing from the result is left alone.

``lit`` is the targets this output kind's driver says it has lit (``RuntimeState.lit``). The
driver writes it back after its sends succeed.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping

from .model import Claim

Decision = Mapping[str, Claim | None]


def first_live_claim_wins(claims: Iterable[Claim], lit: Collection[str] = (),
                          restart: bool = False) -> dict[str, Claim | None]:
    """The default rule.

    1. A Test override's claim wins its target outright (the first alert's, if two test one).
    2. Only live alerts claim (a log-only alert never takes a target from a live one). Among the
       live claims that have something to show, the alert first in the house list wins.
    3. A target live alerts own but none shows anything on is turned off, except on the first
       evaluation after a start (``restart``): then only targets in ``lit`` are turned off, and
       an unlit one is left alone.
    4. Every target in ``lit`` that no live claim holds is turned off: its alert left live, went
       off, or was deleted.
    """
    decision: dict[str, Claim | None] = {}
    ordered = sorted(claims, key=lambda c: c.priority)
    tested: set[str] = set()
    for claim in ordered:
        if claim.test and claim.target not in tested:
            tested.add(claim.target)
            decision[claim.target] = claim if claim.looks is not None else None
    lit_set = set(lit)
    for claim in ordered:
        if claim.test or not claim.live or claim.target in tested:
            continue
        if decision.get(claim.target) is None and claim.looks is not None:
            decision[claim.target] = claim
        elif not restart or claim.target in lit_set:
            decision.setdefault(claim.target, None)
    for target in lit_set:
        decision.setdefault(target, None)
    return decision
