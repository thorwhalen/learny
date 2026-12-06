"""The curriculum optimiser on a toy lexicon with a known best answer."""

import pytest

from learny.curriculum import (
    Costs,
    DerivedFormCosts,
    Lexicon,
    beam_sequence,
    best_subset_ilp,
    chunk_cost,
    coverage_curve,
    order_baseline,
    zipf_weights,
)

# a toy "writing system": letters a b c d, with B and D derived from b and d by one rule
WORDS = {"ab": 10, "abc": 6, "cab": 5, "dd": 1, "a": 8, "c": 2, "bd": 1}


@pytest.fixture
def lex():
    return Lexicon([set(w) for w in WORDS], weights=list(WORDS.values()))


def test_value_counts_only_fully_spellable_items(lex):
    assert lex.value({"a"}) == 8
    assert lex.value({"a", "b"}) == 18
    assert lex.value({"a", "b", "c"}) == 31
    assert lex.value(set()) == 0


def test_beam_beats_the_alphabetical_baseline_on_area(lex):
    plan = beam_sequence(lex, steps=3, budget=2)
    base = order_baseline(sorted(lex.alphabet, reverse=True), chunk_size=1, steps=3)
    area = lambda steps: sum(v for _, v in coverage_curve(lex, steps))  # noqa: E731
    assert area(plan.steps) >= area(base)
    assert plan.steps[0] == frozenset()
    assert all(a < b for a, b in zip(plan.steps, plan.steps[1:])), "nested, growing"


def test_the_first_step_is_the_best_value_for_its_cost(lex):
    plan = beam_sequence(lex, steps=1, budget=1)
    assert plan.steps[1] == frozenset({"a"})  # 8 for one symbol; 'c' gives only 2


def test_a_budget_limits_each_step(lex):
    plan = beam_sequence(lex, steps=4, budget=1)
    assert all(len(b - a) <= 1 for a, b in zip(plan.steps, plan.steps[1:]))


def test_forbid_vetoes_a_step(lex):
    never_a = lambda chunk, previous: "a" in chunk  # noqa: E731
    plan = beam_sequence(lex, steps=3, budget=2, forbid=never_a)
    assert all("a" not in s for s in plan.steps)


def test_within_and_must_reach_decompose_a_target(lex):
    target = frozenset({"a", "b", "c"})
    plan = beam_sequence(
        lex, steps=4, budget=2, within=target, must_reach=target, width=20
    )
    assert plan.steps[-1] == target
    assert all(step <= target for step in plan.steps)


def test_derived_forms_are_cheaper_once_their_base_is_known():
    costs = DerivedFormCosts(
        derived={"B": ("b", "caps")}, derived_cost=0.4, rule_cost=0.3
    )
    assert costs.of("B", frozenset({"b"})) == pytest.approx(0.7)  # form + the rule once
    assert costs.of("B", frozenset({"b", "B2"})) == pytest.approx(0.7)
    assert costs.of("B", frozenset()) == pytest.approx(
        1.7
    )  # base cost too, no base known
    assert chunk_cost(costs, {"B", "b"}, frozenset()) == pytest.approx(1.0 + 0.7)
    known = frozenset({"b", "B"})
    assert costs.of("D", known) == 1.0  # not derived: a plain symbol
    twice = DerivedFormCosts(derived={"B": ("b", "caps"), "D": ("d", "caps")})
    assert twice.of("D", frozenset({"d", "B"})) == pytest.approx(
        0.35
    )  # rule already paid


def test_coverage_curve_charges_the_costs(lex):
    costs = Costs(base=1.0, overrides={"c": 3.0})
    curve = coverage_curve(lex, [{"a"}, {"a", "b"}, {"a", "b", "c"}], costs=costs)
    assert [c for c, _ in curve] == [1.0, 2.0, 5.0]
    assert [v for _, v in curve] == [8, 18, 31]


def test_zipf_weights():
    assert zipf_weights([5.0, 3.0, None], default=0.0) == [100.0, 1.0, 0.0]


def test_weights_must_match_items():
    with pytest.raises(ValueError):
        Lexicon([{"a"}], weights=[1, 2])


def test_ilp_finds_the_exact_best_subset_for_a_budget(lex):
    pytest.importorskip("scipy")
    assert best_subset_ilp(lex, budget=2) == frozenset({"a", "b"})  # 18, beats a+c (10)
    assert best_subset_ilp(lex, budget=3) == frozenset({"a", "b", "c"})  # 31
    assert best_subset_ilp(lex, budget=0) == frozenset()


def test_items_needing_more_new_symbols_than_fit_still_make_progress():
    big = Lexicon([set("abcdefg")], weights=[1])
    plan = beam_sequence(big, steps=8, budget=10)
    assert plan.steps[-1] == frozenset("abcdefg")
    tight = Lexicon([set("abc")])
    assert len(beam_sequence(tight, steps=3, budget=1).steps[-1]) == 3


def test_plain_sets_and_arrays_are_accepted_for_start_and_weights():
    np = pytest.importorskip("numpy")
    lex = Lexicon([{"a"}, {"a", "b"}], weights=np.array([1.0, 2.0]))
    plan = beam_sequence(lex, steps=1, budget=1, start={"a"}, within={"a", "b"})
    assert plan.steps == (frozenset("a"), frozenset("ab"))


def test_a_duck_typed_cost_model_works_without_order():
    class Pricey:
        def of(self, symbol, known):
            return 2.0

    assert chunk_cost(Pricey(), {"a", "b"}, frozenset()) == 4.0
    lex = Lexicon([{"a"}], weights=[1])
    assert beam_sequence(lex, steps=1, budget=2, costs=Pricey()).steps[-1] == {"a"}


def test_must_reach_reports_when_it_was_not_reached(lex):
    plan = beam_sequence(lex, steps=1, budget=1, must_reach={"a", "b", "c", "z"})
    assert plan.reached is False
    ok = beam_sequence(lex, steps=4, budget=2, must_reach={"a", "b"})
    assert ok.reached and {"a", "b"} <= ok.steps[-1]


def test_a_rule_is_not_paid_twice_and_none_is_a_rule_like_any_other():
    costs = DerivedFormCosts(derived={"B": ("b", None)}, derived_cost=0.35, rule_cost=0.3)
    assert costs.of("B", frozenset({"b"})) == pytest.approx(0.65)  # plain b is no rule use
    assert costs.of("B", frozenset({"b", "B"})) == pytest.approx(0.35)


def test_a_derived_form_of_an_expensive_base_pays_that_bases_cost():
    costs = DerivedFormCosts(
        overrides={"b": 2.0}, derived={"B": ("b", "caps")}, derived_cost=0.5, rule_cost=0
    )
    assert costs.of("B", frozenset()) == pytest.approx(2.5)
    chain = DerivedFormCosts(derived={"C": ("B", "r"), "B": ("b", "r")})
    assert chain.order({"C", "B", "b"}) == ["b", "B", "C"]


def test_integers_sort_naturally_and_mixed_symbols_do_not_crash():
    assert Costs().order({10, 2, 1}) == [1, 2, 10]
    assert len(Costs().order({1, "a"})) == 2


def test_start_is_free_in_the_curve_and_forbid_sees_it(lex):
    seen = []
    beam_sequence(
        lex, steps=1, budget=2, start={"a"}, forbid=lambda c, prev: seen.append(prev)
    )
    assert seen and all(p == frozenset("a") for p in seen)
    curve = coverage_curve(lex, [{"a"}, {"a", "b"}], start={"a"})
    assert [c for c, _ in curve] == [0.0, 1.0]


def test_ilp_edge_cases():
    pytest.importorskip("scipy")
    assert best_subset_ilp(Lexicon([]), budget=3) == frozenset()
    with pytest.raises(RuntimeError):
        best_subset_ilp(Lexicon([{"a"}]), budget=-1)
