"""Weighted option deduction: prune, rank, descend, backtrack.

Pure logic. An Option carries an availability predicate and a weight, both
able to read the engine context (the Simulation in villager.py, a stub in
tests). The engine decides what is feasible; this module only orders and
descends, so a dead branch falls through to the next sibling.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass

MAX_OPTION_DEPTH = 3


@dataclass(frozen=True)
class Option:
    """One decision node: a leaf action, or a branch into child options."""
    id: str
    goal: str
    weight: float | Callable[[object], float] = 1.0
    action: str | None = None
    available: Callable[[object], bool] | None = None
    children: tuple["Option", ...] = ()


@dataclass(frozen=True)
class Deduction:
    """A resolved action and the path that reached it, one (option id, weight) per level."""
    action: str
    path: tuple[tuple[str, float], ...] = ()


def option_weight(option: Option, ctx: object) -> float:
    weight = option.weight(ctx) if callable(option.weight) else option.weight
    weight = float(weight)
    # A non-finite weight would make the recorded path non-JSON-safe.
    return weight if math.isfinite(weight) else 0.0


def _available(option: Option, ctx: object) -> bool:
    return option.available is None or bool(option.available(ctx))


def deduce_all(options: tuple[Option, ...] | list[Option], ctx: object,
               active_goals: frozenset[str] | set[str] | None = None,
               depth: int = 0, path: tuple[tuple[str, float], ...] = ()) -> Iterator[Deduction]:
    """Every resolvable action, best first.

    Depth-first over options ranked by weight, skipping options whose goal is
    not active or that are unavailable. A branch with no resolvable child
    yields nothing, so the caller naturally backtracks to the next sibling.
    """
    if depth >= MAX_OPTION_DEPTH:
        return
    feasible = [option for option in options
                if (active_goals is None or option.goal in active_goals)
                and _available(option, ctx)]
    # sorted() is stable, so equal weights keep declaration order. The weight is
    # read once per option so the path records exactly what the ranking used.
    scored = sorted(((option_weight(option, ctx), option) for option in feasible),
                    key=lambda pair: pair[0], reverse=True)
    for weight, option in scored:
        step = (*path, (option.id, weight))
        if option.children:
            yield from deduce_all(option.children, ctx, active_goals, depth + 1, step)
        elif option.action is not None:
            yield Deduction(option.action, step)


def deduce(options: tuple[Option, ...] | list[Option], ctx: object,
           active_goals: frozenset[str] | set[str] | None = None) -> Deduction | None:
    """The single best resolvable action, or None when nothing is feasible."""
    return next(iter(deduce_all(options, ctx, active_goals)), None)
