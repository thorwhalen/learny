# learny.curriculum

Which symbols to teach, and in what order, against a lexicon of things they spell.

Teaching a writing system (kana, Hangul, Cyrillic for Latin readers, decodable-text
phonics, kanji) is one problem: a **symbol inventory** where each symbol has a learning
cost (that may drop once a related symbol is known), and a **lexicon** of items, each
needing a *set* of symbols and carrying a weight (its frequency). An item counts only
when *all* its symbols are known, so the value of a set of symbols is supermodular and
greedy selection has no 1 - 1/e guarantee. Two questions follow:

1. the best set for a budget: [`best_subset_ilp()`](#learny.curriculum.best_subset_ilp) (exact, optional `scipy`);
2. a nested sequence of sets that maximises the area under the items-unlocked curve:
   [`beam_sequence()`](#learny.curriculum.beam_sequence).

```pycon
>>> items = [("cat", "cat"), ("act", "act"), ("tac", "tac"), ("at", "at"), ("a", "a")]
>>> lex = Lexicon([set(w) for _, w in items], weights=[5, 3, 1, 4, 2])
>>> lex.value({"a", "t"}), lex.value({"a", "t", "c"})
(6.0, 15.0)
>>> seq = beam_sequence(lex, steps=2, budget=2)
>>> [sorted(step) for step in seq.steps]
[[], ['a', 't'], ['a', 'c', 't']]
>>> [round(v) for _, v in coverage_curve(lex, seq.steps)]
[0, 6, 15]
```

The seams (defaults need no dependency):

`costs` (a keyword of [`beam_sequence()`](#learny.curriculum.beam_sequence))
: Anything with `of(symbol, known) -> float` and, optionally, `order(chunk)` (the
  order to learn a chunk in): a [`CostModel`](#learny.curriculum.CostModel). [`Costs`](#learny.curriculum.Costs) is flat;
  [`DerivedFormCosts`](#learny.curriculum.DerivedFormCosts) charges less for a symbol derived from a known base (a
  voiced kana after its base) and a one-off cost per rule.

`value` (the lexicon’s `weights`)
: Counts, or [`zipf_weights()`](#learny.curriculum.zipf_weights); a pseudo-item (a sentence template, a particle) is
  just another item, weighted by its usefulness.

`forbid` (a keyword of [`beam_sequence()`](#learny.curriculum.beam_sequence))
: `forbid(chunk, previous_chunk) -> bool` vetoes a step (look-alikes in adjacent
  steps, say); the first step’s “previous chunk” is `start`.

`search`
: [`beam_sequence()`](#learny.curriculum.beam_sequence) for a nested sequence (candidate chunks built from the
  *missing sets* of nearly-spellable items: fast and exact about gains), and
  [`best_subset_ilp()`](#learny.curriculum.best_subset_ilp) for the best set for a budget. A search is a function
  `(lexicon, *, budget, ...) -> result`: write another and call it the same way.

Items are collections of symbols (a `str` item is its characters; use a tuple or set
for multi-character symbols such as `"shi"`).

Evaluation, as in Loach and Wang (2016): cumulative coverage against cost,
[`coverage_curve()`](#learny.curriculum.coverage_curve), compared with baselines such as [`order_baseline()`](#learny.curriculum.order_baseline).

### Functions

| [`beam_sequence`](#learny.curriculum.beam_sequence)(lex, \*, steps, budget[, ...])   | A nested sequence K1 ⊂ K2 ⊂ … maximising the area under the items-spellable curve.                                                                    |
|-------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`best_subset_ilp`](#learny.curriculum.best_subset_ilp)(lex, \*, budget[, costs, ...]) | The best set of symbols for `budget` (set-union knapsack), exactly, with HiGHS.                                                                       |
| [`chunk_cost`](#learny.curriculum.chunk_cost)(costs, chunk, known)                | Cost of adding `chunk` to `known`, learned in `costs.order(chunk)` when it has one (else sorted): each symbol is charged given what is known by then. |
| [`coverage_curve`](#learny.curriculum.coverage_curve)(lex, steps, \*[, costs, start]) | `[(cumulative cost, value unlocked), ...]` along a nested sequence of sets, the cost counted from `start` (already known, free).                      |
| [`missing_chunks`](#learny.curriculum.missing_chunks)(lex, known, budget, costs, \*)  | Candidate chunks of new symbols within `budget`, each with the value it unlocks.                                                                      |
| [`order_baseline`](#learny.curriculum.order_baseline)(order, \*, chunk_size, steps)   | Nested sets from a fixed symbol order (canonical, by frequency...): the baseline a searched sequence is compared against.                             |
| [`zipf_weights`](#learny.curriculum.zipf_weights)(zipf_scores, \*[, default])       | Frequency weights from Zipf scores (`10 ** (zipf - 3)` per million words).                                                                            |

### Classes

| [`CostModel`](#learny.curriculum.CostModel)(\*args, \*\*kwargs)                     | What a `costs` seam must offer: `of`; `order` is optional (see [`chunk_cost()`](#learny.curriculum.chunk_cost)).                                                                  |
|----------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`Costs`](#learny.curriculum.Costs)([base, overrides])                          | Flat costs: every symbol costs `base`; `overrides` sets particular ones.                                                                                                                        |
| [`DerivedFormCosts`](#learny.curriculum.DerivedFormCosts)([base, overrides, derived, ...]) | Costs where some symbols derive from a base by a rule (a voiced kana, an accent).                                                                                                               |
| [`Lexicon`](#learny.curriculum.Lexicon)(items[, weights])                         | Items, each a set of symbols, with weights.                                                                                                                                                     |
| [`Plan`](#learny.curriculum.Plan)(steps, area[, reached])                      | A nested sequence of known sets `steps[0] ⊂ steps[1] ⊂ ...` (`steps[0]` is the start), the `area` under the value curve of the steps after it, and whether `must_reach` (if given) was reached. |

### *class* learny.curriculum.CostModel(\*args, \*\*kwargs)

Bases: [`Protocol`](https://docs.python.org/3/library/typing.html#typing.Protocol)

What a `costs` seam must offer: `of`; `order` is optional (see
[`chunk_cost()`](#learny.curriculum.chunk_cost)).

### *class* learny.curriculum.Costs(base=1.0, overrides=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Flat costs: every symbol costs `base`; `overrides` sets particular ones.

#### order(chunk)

The order to learn a chunk in: as sorted.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)

### *class* learny.curriculum.DerivedFormCosts(base=1.0, overrides=dict(), derived=dict(), derived_cost=0.35, rule_cost=0.3)

Bases: [`Costs`](#learny.curriculum.Costs)

Costs where some symbols derive from a base by a rule (a voiced kana, an accent).

`derived` maps a symbol to `(base_symbol, rule)`. A derived symbol costs
`derived_cost` once its base is known (the rule applied to a known shape), else
the base’s cost plus `derived_cost`; the first symbol to use each `rule` also
pays `rule_cost` once. Bases are ordered before the forms derived from them
(a base that is itself derived goes first, by depth).

#### order(chunk)

The order to learn a chunk in: as sorted.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)

### *class* learny.curriculum.Lexicon(items, weights=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Items, each a set of symbols, with weights. Spellability is a bitmask test.

```pycon
>>> Lexicon([{"a"}, {"a", "b"}], weights=[1, 2]).value({"a"})
1.0
```

### *class* learny.curriculum.Plan(steps, area, reached=True)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A nested sequence of known sets `steps[0] ⊂ steps[1] ⊂ ...` (`steps[0]` is the
start), the `area` under the value curve of the steps after it, and whether
`must_reach` (if given) was reached.

### learny.curriculum.beam_sequence(lex, , steps, budget, costs=Costs(base=1.0, overrides={}), width=12, start=frozenset({}), must_reach=None, within=None, min_new=0.0, forbid=None)

A nested sequence K1 ⊂ K2 ⊂ … maximising the area under the items-spellable curve.

`budget` is the most one step may cost. `within` restricts the symbols to a
universe (to decompose a fixed target set); `must_reach` stops once a step equals
that target. `min_new`: a step must unlock at least this much value.
`forbid(chunk, previous_chunk)` vetoes a chunk; `steps[0]` is `start`, which
`forbid` sees as the first “previous chunk”. The beam maximises value per step, not
value per cost: `budget` bounds a step, and [`coverage_curve()`](#learny.curriculum.coverage_curve) is how a plan’s
cost is read. If `must_reach` is not reached within `steps`, the best plan found
comes back with `reached=False`.

* **Return type:**
  [`Plan`](#learny.curriculum.Plan)

### learny.curriculum.best_subset_ilp(lex, , budget, costs=Costs(base=1.0, overrides={}), time_limit=30.0)

The best set of symbols for `budget` (set-union knapsack), exactly, with HiGHS.

Needs `scipy` (`scipy.optimize.milp`). Costs are additive here: each symbol costs
`costs.of(symbol, frozenset())` (no discount for known bases, which is not linear);
a derived symbol is therefore charged as if its base were unknown (base plus the
derived cost plus its rule), a pessimistic bound; items with the same symbol set
are aggregated first. The LP bound is loose past small
budgets, so `time_limit` caps the solve and the best set found is returned.

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)

### learny.curriculum.chunk_cost(costs, chunk, known)

Cost of adding `chunk` to `known`, learned in `costs.order(chunk)` when it
has one (else sorted): each symbol is charged given what is known by then.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### learny.curriculum.coverage_curve(lex, steps, , costs=Costs(base=1.0, overrides={}), start=frozenset({}))

`[(cumulative cost, value unlocked), ...]` along a nested sequence of sets,
the cost counted from `start` (already known, free).

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]

### learny.curriculum.missing_chunks(lex, known, budget, costs, , max_size=6, top=400, seed_unions=120, union_depth=2)

Candidate chunks of new symbols within `budget`, each with the value it unlocks.

Only unions of the *missing sets* of nearly-spellable items can unlock anything, so
candidates are those missing sets (the `top` best by value per cost seed them) and
unions of up to `union_depth + 1` of them. When nothing can be unlocked within
`budget` and `max_size` (every item needs more new symbols than fit), the
cheapest single symbols are offered instead (gain 0), so a plan can still make
progress toward the larger items. Returns `[(chunk, gain), ...]`.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]

### learny.curriculum.order_baseline(order, , chunk_size, steps, start=frozenset({}))

Nested sets from a fixed symbol order (canonical, by frequency…): the baseline
a searched sequence is compared against.

```pycon
>>> [sorted(s) for s in order_baseline("abcde", chunk_size=2, steps=2)]
[[], ['a', 'b'], ['a', 'b', 'c', 'd']]
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)

### learny.curriculum.zipf_weights(zipf_scores, , default=0.0)

Frequency weights from Zipf scores (`10 ** (zipf - 3)` per million words).

```pycon
>>> zipf_weights([4.0, 3.0, None], default=0.5)
[10.0, 1.0, 0.5]
```
