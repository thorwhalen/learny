"""Which symbols to teach, and in what order, against a lexicon of things they spell.

Teaching a writing system (kana, Hangul, Cyrillic for Latin readers, decodable-text
phonics, kanji) is one problem: a **symbol inventory** where each symbol has a learning
cost (that may drop once a related symbol is known), and a **lexicon** of items, each
needing a *set* of symbols and carrying a weight (its frequency). An item counts only
when *all* its symbols are known, so the value of a set of symbols is supermodular and
greedy selection has no 1 - 1/e guarantee. Two questions follow:

(a) the best set for a budget: :func:`best_subset_ilp` (exact, optional ``scipy``);
(b) a nested sequence of sets that maximises the area under the items-unlocked curve:
    :func:`beam_sequence`.

>>> items = [("cat", "cat"), ("act", "act"), ("tac", "tac"), ("at", "at"), ("a", "a")]
>>> lex = Lexicon([set(w) for _, w in items], weights=[5, 3, 1, 4, 2])
>>> lex.value({"a", "t"}), lex.value({"a", "t", "c"})
(6.0, 15.0)
>>> seq = beam_sequence(lex, steps=2, budget=2)
>>> [sorted(step) for step in seq.steps]
[[], ['a', 't'], ['a', 'c', 't']]
>>> [round(v) for _, v in coverage_curve(lex, seq.steps)]
[0, 6, 15]

The seams (defaults need no dependency):

``costs`` (a keyword of :func:`beam_sequence`)
    Anything with ``of(symbol, known) -> float`` and, optionally, ``order(chunk)`` (the
    order to learn a chunk in): a :class:`CostModel`. :class:`Costs` is flat;
    :class:`DerivedFormCosts` charges less for a symbol derived from a known base (a
    voiced kana after its base) and a one-off cost per rule.
``value`` (the lexicon's ``weights``)
    Counts, or :func:`zipf_weights`; a pseudo-item (a sentence template, a particle) is
    just another item, weighted by its usefulness.
``forbid`` (a keyword of :func:`beam_sequence`)
    ``forbid(chunk, previous_chunk) -> bool`` vetoes a step (look-alikes in adjacent
    steps, say); the first step's "previous chunk" is ``start``.
``search``
    :func:`beam_sequence` for a nested sequence (candidate chunks built from the
    *missing sets* of nearly-spellable items: fast and exact about gains), and
    :func:`best_subset_ilp` for the best set for a budget. A search is a function
    ``(lexicon, *, budget, ...) -> result``: write another and call it the same way.

Items are collections of symbols (a ``str`` item is its characters; use a tuple or set
for multi-character symbols such as ``"shi"``).

Evaluation, as in Loach and Wang (2016): cumulative coverage against cost,
:func:`coverage_curve`, compared with baselines such as :func:`order_baseline`.
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Callable, Collection, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Optional, Protocol

Symbol = Hashable


class CostModel(Protocol):
    """What a ``costs`` seam must offer: ``of``; ``order`` is optional (see
    :func:`chunk_cost`)."""

    def of(self, symbol: Symbol, known: frozenset) -> float: ...


def _sort_key(symbol) -> tuple:
    return (str(type(symbol)), str(symbol))


def _ordered(symbols: Iterable[Symbol], key=None) -> list:
    """Sorted naturally when the symbols compare (``1, 2, 10``), else by type and text."""
    symbols = list(symbols)
    try:
        return sorted(symbols, key=(lambda s: (key(s), s)) if key else None)
    except TypeError:
        return sorted(symbols, key=lambda s: ((key(s) if key else 0), _sort_key(s)))


def chunk_cost(costs: CostModel, chunk: Iterable[Symbol], known: frozenset) -> float:
    """Cost of adding ``chunk`` to ``known``, learned in ``costs.order(chunk)`` when it
    has one (else sorted): each symbol is charged given what is known by then."""
    order = getattr(costs, "order", None)
    learned, total = set(known), 0.0
    for symbol in order(chunk) if order else _ordered(chunk):
        total += costs.of(symbol, frozenset(learned))
        learned.add(symbol)
    return total


@dataclass(frozen=True)
class Costs:
    """Flat costs: every symbol costs ``base``; ``overrides`` sets particular ones."""

    base: float = 1.0
    overrides: Mapping[Symbol, float] = field(default_factory=dict)

    def of(self, symbol: Symbol, known: frozenset) -> float:
        return self.overrides.get(symbol, self.base)

    def order(self, chunk: Iterable[Symbol]) -> list:
        """The order to learn a chunk in: as sorted."""
        return _ordered(chunk)


@dataclass(frozen=True)
class DerivedFormCosts(Costs):
    """Costs where some symbols derive from a base by a rule (a voiced kana, an accent).

    ``derived`` maps a symbol to ``(base_symbol, rule)``. A derived symbol costs
    ``derived_cost`` once its base is known (the rule applied to a known shape), else
    the base's cost plus ``derived_cost``; the first symbol to use each ``rule`` also
    pays ``rule_cost`` once. Bases are ordered before the forms derived from them
    (a base that is itself derived goes first, by depth).
    """

    derived: Mapping[Symbol, tuple[Symbol, Hashable]] = field(default_factory=dict)
    derived_cost: float = 0.35
    rule_cost: float = 0.3

    def of(self, symbol: Symbol, known: frozenset) -> float:
        if symbol not in self.derived:
            return super().of(symbol, known)
        base_symbol, rule = self.derived[symbol]
        cost = self.derived_cost
        if base_symbol not in known:
            cost += self.of(base_symbol, known)
        if not any(k in self.derived and self.derived[k][1] == rule for k in known):
            cost += self.rule_cost
        return cost

    def _depth(self, symbol: Symbol) -> int:
        depth, seen = 0, set()
        while symbol in self.derived and symbol not in seen:
            seen.add(symbol)
            symbol, depth = self.derived[symbol][0], depth + 1
        return depth

    def order(self, chunk: Iterable[Symbol]) -> list:
        return _ordered(chunk, key=self._depth)


class Lexicon:
    """Items, each a set of symbols, with weights. Spellability is a bitmask test.

    >>> Lexicon([{"a"}, {"a", "b"}], weights=[1, 2]).value({"a"})
    1.0
    """

    def __init__(
        self,
        items: Sequence[Collection[Symbol]],
        weights: Optional[Sequence[float]] = None,
    ):
        self.items = [frozenset(item) for item in items]
        self.weights = [
            float(w) for w in ([1.0] * len(self.items) if weights is None else weights)
        ]
        if len(self.weights) != len(self.items):
            raise ValueError("weights and items differ in length")
        self.alphabet = _ordered({s for it in self.items for s in it})
        self._bit = {s: 1 << i for i, s in enumerate(self.alphabet)}
        self._masks = [self._mask(it) for it in self.items]

    def _mask(self, symbols: Iterable[Symbol]) -> int:
        mask = 0
        for s in symbols:
            mask |= self._bit.get(s, 0)
        return mask

    def spellable(self, known: Iterable[Symbol]) -> list[bool]:
        k = self._mask(known)
        return [not (m & ~k) for m in self._masks]

    def value(self, known: Iterable[Symbol]) -> float:
        k = self._mask(known)
        return float(sum(w for m, w in zip(self._masks, self.weights) if not (m & ~k)))

    def items_in(self, known: Iterable[Symbol]) -> list[frozenset]:
        return [it for it, ok in zip(self.items, self.spellable(known)) if ok]


def zipf_weights(zipf_scores: Iterable[Optional[float]], *, default: float = 0.0):
    """Frequency weights from Zipf scores (``10 ** (zipf - 3)`` per million words).

    >>> zipf_weights([4.0, 3.0, None], default=0.5)
    [10.0, 1.0, 0.5]
    """
    return [default if z is None else 10 ** (z - 3) for z in zipf_scores]


def missing_chunks(
    lex: Lexicon,
    known: frozenset,
    budget: float,
    costs: CostModel,
    *,
    max_size: int = 6,
    top: int = 400,
    seed_unions: int = 120,
    union_depth: int = 2,
) -> list[tuple[frozenset, float]]:
    """Candidate chunks of new symbols within ``budget``, each with the value it unlocks.

    Only unions of the *missing sets* of nearly-spellable items can unlock anything, so
    candidates are those missing sets (the ``top`` best by value per cost seed them) and
    unions of up to ``union_depth + 1`` of them. When nothing can be unlocked within
    ``budget`` and ``max_size`` (every item needs more new symbols than fit), the
    cheapest single symbols are offered instead (gain 0), so a plan can still make
    progress toward the larger items. Returns ``[(chunk, gain), ...]``.
    """
    missing: dict[frozenset, float] = defaultdict(float)
    for item, weight in zip(lex.items, lex.weights):
        gap = item - known
        if gap and len(gap) <= max_size:
            missing[gap] += weight
    masked = [(lex._mask(gap), w) for gap, w in missing.items()]
    cost_of: dict[frozenset, float] = {}

    def cost(chunk: frozenset) -> float:
        if chunk not in cost_of:
            cost_of[chunk] = chunk_cost(costs, chunk, known)
        return cost_of[chunk]

    def gain(chunk: frozenset) -> float:
        outside = ~lex._mask(chunk)
        return sum(w for gap, w in masked if not (gap & outside))

    seeds = sorted(
        (g for g in missing if cost(g) <= budget + 1e-9),
        key=lambda g: gain(g) / max(cost(g), 1e-6),
        reverse=True,
    )[:top]
    seen, found = set(seeds), list(seeds)
    for _ in range(union_depth):
        fresh = []
        for a, b in itertools.product(found[:top], seeds[:seed_unions]):
            union = a | b
            if (
                union not in seen
                and len(union) <= max_size
                and cost(union) <= budget + 1e-9
            ):
                seen.add(union)
                fresh.append(union)
        found.extend(fresh)
    if not found:
        singles = [frozenset({s}) for s in lex.alphabet if s not in known]
        cheap = sorted((c for c in singles if cost(c) <= budget + 1e-9), key=cost)
        return [(c, 0.0) for c in cheap[:top]]
    return [(chunk, gain(chunk)) for chunk in found]


@dataclass(frozen=True)
class Plan:
    """A nested sequence of known sets ``steps[0] ⊂ steps[1] ⊂ ...`` (``steps[0]`` is the
    start), the ``area`` under the value curve of the steps after it, and whether
    ``must_reach`` (if given) was reached."""

    steps: tuple[frozenset, ...]
    area: float
    reached: bool = True


def beam_sequence(
    lex: Lexicon,
    *,
    steps: int,
    budget: float,
    costs: CostModel = Costs(),
    width: int = 12,
    start: Collection[Symbol] = frozenset(),
    must_reach: Optional[Collection[Symbol]] = None,
    within: Optional[Collection[Symbol]] = None,
    min_new: float = 0.0,
    forbid: Optional[Callable[[frozenset, frozenset], bool]] = None,
) -> Plan:
    """A nested sequence K1 ⊂ K2 ⊂ … maximising the area under the items-spellable curve.

    ``budget`` is the most one step may cost. ``within`` restricts the symbols to a
    universe (to decompose a fixed target set); ``must_reach`` stops once a step equals
    that target. ``min_new``: a step must unlock at least this much value.
    ``forbid(chunk, previous_chunk)`` vetoes a chunk; ``steps[0]`` is ``start``, which
    ``forbid`` sees as the first "previous chunk". The beam maximises value per step, not
    value per cost: ``budget`` bounds a step, and :func:`coverage_curve` is how a plan's
    cost is read. If ``must_reach`` is not reached within ``steps``, the best plan found
    comes back with ``reached=False``.
    """
    start = frozenset(start)
    within = None if within is None else frozenset(within)
    must_reach = None if must_reach is None else frozenset(must_reach)
    beam = [(0.0, (start,))]
    for _ in range(steps):
        nxt: dict[frozenset, tuple] = {}
        for area, seq in beam:
            known, v0 = seq[-1], lex.value(seq[-1])
            previous = known - (seq[-2] if len(seq) > 1 else frozenset())
            for chunk, gain in missing_chunks(lex, known, budget, costs):
                if within is not None and not chunk <= within:
                    continue
                if forbid is not None and forbid(chunk, previous):
                    continue
                if gain < min_new:
                    continue
                merged = known | chunk
                cand = (area + v0 + gain, seq + (merged,))
                if merged not in nxt or nxt[merged][0] < cand[0]:
                    nxt[merged] = cand
        if not nxt:
            break
        beam = sorted(nxt.values(), key=lambda t: -t[0])[:width]
        if must_reach is not None:
            hits = [b for b in beam if must_reach <= b[1][-1]]
            if hits:
                best = max(hits, key=lambda t: t[0])
                return Plan(best[1], best[0])
    best = beam[0]
    reached = must_reach is None or must_reach <= best[1][-1]
    return Plan(best[1], best[0], reached=reached)


def coverage_curve(
    lex: Lexicon,
    steps: Iterable[Collection[Symbol]],
    *,
    costs: CostModel = Costs(),
    start: Collection[Symbol] = frozenset(),
) -> list[tuple[float, float]]:
    """``[(cumulative cost, value unlocked), ...]`` along a nested sequence of sets,
    the cost counted from ``start`` (already known, free)."""
    known = frozenset(start)
    spent, curve = 0.0, []
    for step in steps:
        step = frozenset(step)
        spent += chunk_cost(costs, step - known, known)
        known = known | step
        curve.append((spent, lex.value(known)))
    return curve


def order_baseline(
    order: Sequence[Symbol],
    *,
    chunk_size: int,
    steps: int,
    start: frozenset = frozenset(),
) -> tuple:
    """Nested sets from a fixed symbol order (canonical, by frequency...): the baseline
    a searched sequence is compared against.

    >>> [sorted(s) for s in order_baseline("abcde", chunk_size=2, steps=2)]
    [[], ['a', 'b'], ['a', 'b', 'c', 'd']]
    """
    out, known = [start], set(start)
    pool = [s for s in order if s not in known]
    for i in range(steps):
        known |= set(pool[i * chunk_size : (i + 1) * chunk_size])
        out.append(frozenset(known))
    return tuple(out)


def best_subset_ilp(
    lex: Lexicon, *, budget: float, costs: CostModel = Costs(), time_limit: float = 30.0
) -> frozenset:
    """The best set of symbols for ``budget`` (set-union knapsack), exactly, with HiGHS.

    Needs ``scipy`` (``scipy.optimize.milp``). Costs are additive here: each symbol costs
    ``costs.of(symbol, frozenset())`` (no discount for known bases, which is not linear);
    a derived symbol is therefore charged as if its base were unknown (base plus the
    derived cost plus its rule), a pessimistic bound; items with the same symbol set
    are aggregated first. The LP bound is loose past small
    budgets, so ``time_limit`` caps the solve and the best set found is returned.
    """
    try:
        import numpy as np
        from scipy.optimize import Bounds, LinearConstraint, milp
        from scipy.sparse import lil_matrix
    except ImportError as e:  # pragma: no cover
        raise ImportError("best_subset_ilp needs scipy") from e
    groups: dict[frozenset, float] = defaultdict(float)
    for item, weight in zip(lex.items, lex.weights):
        groups[item] += weight
    sets, weights = list(groups), list(groups.values())
    if not lex.items:
        return frozenset()
    symbols = lex.alphabet
    n_s, n_g = len(symbols), len(sets)
    index = {s: i for i, s in enumerate(symbols)}
    # variables: x_symbol (n_s) then y_group (n_g); y_g <= x_s for each s in group g
    rows = sum(len(g) for g in sets)
    a = lil_matrix((rows + 1, n_s + n_g))
    row = 0
    for j, group in enumerate(sets):
        for s in group:
            a[row, n_s + j], a[row, index[s]] = 1, -1
            row += 1
    for s in symbols:
        a[rows, index[s]] = costs.of(s, frozenset())
    upper = np.concatenate([np.zeros(rows), [budget]])
    cons = LinearConstraint(a.tocsr(), -np.inf, upper)
    c = np.concatenate([np.zeros(n_s), -np.array(weights)])
    res = milp(
        c,
        constraints=cons,
        integrality=np.ones(n_s + n_g),
        bounds=Bounds(0, 1),
        options={"time_limit": time_limit},
    )
    if res.x is None:
        raise RuntimeError(
            f"no feasible set (HiGHS status {res.status}): {res.message}"
        )
    return frozenset(s for s, v in zip(symbols, res.x[:n_s]) if v > 0.5)
