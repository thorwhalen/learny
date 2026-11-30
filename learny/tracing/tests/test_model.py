"""Tests for the estimator and the facade.

The contract this file exists to protect: **the log is the source of truth and every
estimate is a rebuildable cache**. If ``test_replay_reproduces_live_state`` fails, the
estimator has picked up a dependence on something outside ``(state, response, item)`` and
can no longer be swapped without a data migration.

All data here is synthetic.
"""

import random

import pytest

from learny.tracing.estimators import (
    RaschEstimator,
    difficulty_from_rank,
    expit,
    logit,
    mark_not_reached,
)
from learny.tracing.model import LearnerModel
from learny.tracing.records import Item, Outcome, Response
from learny.tracing.stores import ResponseLog

WEEK = 7 * 24 * 3600.0


@pytest.fixture
def items():
    """A tiny synthetic bank: two labels, three difficulty bands."""
    return {
        f"q{i}": Item(
            f"q{i}",
            labels=("fractions",) if i % 2 else ("fractions", "area"),
            difficulty=difficulty_from_rank((i % 3) + 1, 3),
        )
        for i in range(12)
    }


@pytest.fixture
def model(items, tmp_path):
    return LearnerModel(items=items, log=ResponseLog(rootdir=tmp_path), estimates={})


def mu(model, student):
    return model.estimates[student]["global"]["mu"]


class TestLinkFunctions:
    @pytest.mark.parametrize("p", [0.01, 0.25, 0.5, 0.75, 0.99])
    def test_logit_expit_round_trip(self, p):
        assert expit(logit(p)) == pytest.approx(p, abs=1e-5)

    def test_expit_does_not_overflow(self):
        assert expit(-1e6) == 0.0
        assert expit(1e6) == 1.0

    def test_difficulty_from_rank_is_monotone(self):
        ds = [difficulty_from_rank(r, 5) for r in range(1, 6)]
        assert ds == sorted(ds) and all(0 < d < 1 for d in ds)

    def test_rank_out_of_range_is_loud(self):
        with pytest.raises(ValueError, match="out of range"):
            difficulty_from_rank(4, 3)


class TestColdStart:
    def test_prediction_sits_between_base_rate_and_a_coin_flip(self):
        """Honest about knowing the item but not the student."""
        est = RaschEstimator()
        cold = est.predict(est.init(), Item("q", difficulty=0.75))
        assert 0.25 < cold < 0.5

    def test_a_confident_prior_recovers_the_base_rate(self):
        est = RaschEstimator(prior_var=1e-6)
        assert est.predict(est.init(), Item("q", difficulty=0.75)) == pytest.approx(0.25, abs=1e-3)

    def test_unknown_difficulty_predicts_a_coin_flip(self):
        est = RaschEstimator()
        assert est.predict(est.init(), Item("q")) == pytest.approx(0.5)

    def test_first_response_moves_more_than_the_tenth(self):
        """Cold start is handled by the shrinking posterior, not a special mode."""
        est = RaschEstimator()
        item = Item("q", labels=("a",), difficulty=0.5)
        r = Response("ada", "q", Outcome.CORRECT)
        states = [est.init()]
        for _ in range(10):
            states.append(est.observe(states[-1], r, item))
        moves = [
            states[i + 1]["global"]["mu"] - states[i]["global"]["mu"] for i in range(10)
        ]
        assert moves[0] > moves[-1] > 0

    def test_uncertainty_shrinks_with_evidence(self):
        est = RaschEstimator()
        item = Item("q", difficulty=0.5)
        state = est.init()
        before = state["global"]["var"]
        for _ in range(5):
            state = est.observe(state, Response("a", "q", Outcome.CORRECT), item)
        assert state["global"]["var"] < before


class TestDifficultyAwareness:
    def test_a_hard_item_right_is_stronger_evidence_than_an_easy_one(self):
        """The property a plain success/failure count cannot have."""
        est = RaschEstimator()
        hard = est.observe(
            est.init(), Response("a", "h", Outcome.CORRECT), Item("h", difficulty=0.9)
        )
        easy = est.observe(
            est.init(), Response("a", "e", Outcome.CORRECT), Item("e", difficulty=0.1)
        )
        assert hard["global"]["mu"] > easy["global"]["mu"]

    def test_an_easy_item_wrong_is_stronger_evidence_than_a_hard_one(self):
        est = RaschEstimator()
        easy = est.observe(
            est.init(), Response("a", "e", Outcome.WRONG), Item("e", difficulty=0.1)
        )
        hard = est.observe(
            est.init(), Response("a", "h", Outcome.WRONG), Item("h", difficulty=0.9)
        )
        assert easy["global"]["mu"] < hard["global"]["mu"]


class TestBlanks:
    def test_mark_not_reached_flags_only_the_trailing_run(self):
        rs = [
            Response("a", f"q{i}", o)
            for i, o in enumerate(["correct", "skipped", "wrong", "skipped", "skipped"])
        ]
        assert [r.meta.get("not_reached", False) for r in mark_not_reached(rs)] == [
            False, False, False, True, True,
        ]

    def test_a_not_reached_blank_is_not_evidence(self):
        est = RaschEstimator()
        blank = Response("a", "q", Outcome.SKIPPED, meta={"not_reached": True})
        assert est.observe(est.init(), blank, Item("q", difficulty=0.5)) == est.init()

    def test_an_interior_blank_is_softer_than_a_wrong_answer(self):
        """Scoring an abstention as wrong is more biased than not scoring it at all."""
        est = RaschEstimator(guess=0.2)
        item = Item("q", difficulty=0.5)
        blank = est.observe(est.init(), Response("a", "q", Outcome.SKIPPED), item)
        wrong = est.observe(est.init(), Response("a", "q", Outcome.WRONG), item)
        assert wrong["global"]["mu"] < blank["global"]["mu"] < 0

    def test_abstentions_can_be_switched_off_entirely(self):
        est = RaschEstimator(abstain_weight=0.0)
        assert est.observe(
            est.init(), Response("a", "q", Outcome.SKIPPED), Item("q")
        ) == est.init()


class TestGuessing:
    def test_a_guessable_item_right_is_weaker_evidence(self):
        item = Item("q", difficulty=0.8)
        r = Response("a", "q", Outcome.CORRECT)
        no_guess = RaschEstimator(guess=0.0)
        mcq = RaschEstimator(guess=0.2)
        assert (
            mcq.observe(mcq.init(), r, item)["global"]["mu"]
            < no_guess.observe(no_guess.init(), r, item)["global"]["mu"]
        )

    def test_prediction_never_falls_below_the_guessing_rate(self):
        est = RaschEstimator(guess=0.2)
        state = est.init()
        for _ in range(30):
            state = est.observe(state, Response("a", "q", Outcome.WRONG), Item("q", difficulty=0.5))
        assert est.predict(state, Item("q", difficulty=0.99)) >= 0.2


class TestForgetting:
    def test_variance_reopens_over_time(self):
        est = RaschEstimator(forget_per_week=0.05)
        item = Item("q", difficulty=0.5)
        state = est.observe(est.init(), Response("a", "q", Outcome.CORRECT, at=0.0), item)
        settled = state["global"]["var"]
        later = est.observe(
            state, Response("a", "q", Outcome.CORRECT, at=10 * WEEK), item
        )
        # ten weeks of inflation before this observation tightened it again
        assert later["global"]["var"] > settled * 0.9

    def test_the_mean_is_never_decayed(self):
        """Inflating variance says 'we know less'; decaying the mean would say
        'the skill got worse', which is a guess."""
        est = RaschEstimator(forget_per_week=0.05)
        item = Item("q", difficulty=0.5)
        state = est.observe(est.init(), Response("a", "q", Outcome.CORRECT, at=0.0), item)
        before = state["global"]["mu"]
        aged = est.predict(state, item, at=52 * WEEK)
        assert est.skill(state).mu == before
        assert aged < est.predict(state, item, at=0.0)  # only less certain, pulled to 0.5

    def test_variance_never_exceeds_the_prior(self):
        est = RaschEstimator(forget_per_week=10.0)
        item = Item("q", difficulty=0.5)
        state = est.observe(est.init(), Response("a", "q", Outcome.CORRECT, at=0.0), item)
        aged = est.observe(state, Response("a", "q", Outcome.CORRECT, at=99 * WEEK), item)
        assert aged["global"]["var"] <= est.prior_var


class TestAggregation:
    def test_compensatory_is_the_default(self):
        est = RaschEstimator()
        assert est.conjunctivity == 0.0

    def test_conjunctive_weights_the_weakest_label(self):
        """With conjunctivity, the label the student is worst at dominates."""
        item = Item("q", labels=("strong", "weak"), difficulty=0.5)
        state = {
            "global": {"mu": 0.0, "var": 0.2, "n": 10, "t": None},
            "labels": {
                "strong": {"mu": 1.5, "var": 0.1, "n": 10, "t": None},
                "weak": {"mu": -1.5, "var": 0.1, "n": 10, "t": None},
            },
        }
        compensatory = RaschEstimator().predict(state, item)
        conjunctive = RaschEstimator(conjunctivity=4.0).predict(state, item)
        assert conjunctive < compensatory

    def test_label_reliability_attenuates_its_influence(self):
        """A label tagged at 0.57 agreement should move the estimate less than one at 1.0."""
        est = RaschEstimator()
        r = Response("a", "q", Outcome.CORRECT)
        full = est.observe(est.init(), r, Item("q", labels={"x": 1.0}, difficulty=0.5))
        noisy = est.observe(
            est.init(), r, Item("q", labels={"x": 0.57, "y": 0.43}, difficulty=0.5)
        )
        def dev(state):
            return est.mastery(state)["x"].deviation.mu

        assert abs(dev(noisy)) < abs(dev(full))


class TestLearning:
    def test_consistent_success_raises_skill(self, model):
        for i in range(10):
            model.record("ada", f"q{i}", "correct")
        assert mu(model, "ada") > 0.5

    def test_consistent_failure_lowers_skill(self, model):
        for i in range(10):
            model.record("ada", f"q{i}", "wrong")
        assert mu(model, "ada") < -0.5

    def test_labels_separate(self, model):
        """Fail only the items carrying 'area'; 'area' should end up the weaker label."""
        for i in range(12):
            good = "area" not in model.items[f"q{i}"].weights
            model.record("ada", f"q{i}", "correct" if good else "wrong")
        m = model.mastery("ada")
        assert m["area"].mu < m["fractions"].mu

    def test_thin_label_evidence_stays_near_the_global_skill(self, model):
        """The shrinkage that makes per-label estimates safe when data is scarce."""
        for i in range(10):
            model.record("ada", f"q{i}", "correct")
        state = model.estimates["ada"]
        for m in model.mastery("ada").values():
            assert abs(m.deviation.mu) < abs(state["global"]["mu"])

    def test_weakest_returns_labels_with_evidence_only(self, model):
        model.record("ada", "q1", "wrong")  # q1 is labelled ('fractions',)
        assert [m.label for m in model.weakest("ada", credible_below=None)] == ["fractions"]

    def test_weakest_orders_several_labels_worst_first(self, model):
        """Regression: sorting must use the posterior mean, not the Skill object."""
        for i in range(12):
            good = "area" not in model.items[f"q{i}"].weights
            model.record("ada", f"q{i}", "correct" if good else "wrong")
        ranked = model.weakest("ada", n=2, credible_below=None)
        assert [m.label for m in ranked] == ["area", "fractions"]
        assert ranked[0].mu < ranked[1].mu

    def test_weakest_respects_n(self, model):
        for i in range(12):
            model.record("ada", f"q{i}", "correct")
        assert len(model.weakest("ada", n=1, credible_below=None)) == 1

    def test_mastery_reports_a_credible_interval(self, model):
        model.record("ada", "q1", "correct")
        m = model.mastery("ada")["fractions"]
        lo, hi = m.interval()
        assert 0.0 < lo < m.probability < hi < 1.0

    def test_confidence_rises_with_evidence(self, model):
        model.record("ada", "q1", "correct")
        first = model.mastery("ada")["fractions"].confidence
        for i in range(3, 12, 2):
            model.record("ada", f"q{i}", "correct")
        assert model.mastery("ada")["fractions"].confidence > first


class TestItemDifficultyIdentifiability:
    def test_difficulty_is_fixed_by_default(self, model):
        """With one learner, skill and difficulty are not jointly identifiable."""
        for i in range(6):
            model.record("ada", f"q{i}", "correct")
        assert "items" not in model.estimates["ada"]

    def test_difficulty_updates_only_when_asked(self, items, tmp_path):
        model = LearnerModel(
            items=items,
            estimator=RaschEstimator(update_difficulty=True),
            log=ResponseLog(rootdir=tmp_path),
            estimates={},
        )
        for i in range(6):
            model.record("ada", f"q{i}", "correct")
        assert "items" in model.estimates["ada"]


class TestGain:
    def test_elo_gain_is_available_and_learns(self, items, tmp_path):
        model = LearnerModel(
            items=items,
            estimator=RaschEstimator(gain="elo"),
            log=ResponseLog(rootdir=tmp_path),
            estimates={},
        )
        for i in range(10):
            model.record("ada", f"q{i}", "correct")
        assert mu(model, "ada") > 0

    def test_unknown_gain_is_loud(self):
        est = RaschEstimator(gain="magic")
        with pytest.raises(ValueError, match="gain must be"):
            est.observe(est.init(), Response("a", "q", Outcome.CORRECT), Item("q"))


class TestReplayContract:
    """The contract that lets the estimator be replaced without a data migration."""

    def test_replay_reproduces_live_state(self, model):
        rng = random.Random(0)
        for k in range(60):
            i = rng.randrange(12)
            outcome = rng.choice(["correct", "wrong", "unanswered"])
            model.record("ada", f"q{i}", outcome, at=float(k) * 3600)
        live = model.estimates["ada"]
        model.estimates.clear()
        model.replay()
        assert model.estimates["ada"] == live

    def test_replay_rebuilds_after_the_cache_is_destroyed(self, model):
        for i in range(8):
            model.record("ada", f"q{i}", "correct")
        expected = model.predict("ada", "q0")
        del model.estimates["ada"]
        model.replay("ada")
        assert model.predict("ada", "q0") == pytest.approx(expected)

    def test_replay_covers_every_student_in_the_log(self, model):
        model.record("ada", "q0", "correct")
        model.record("bob", "q1", "wrong")
        model.estimates.clear()
        model.replay()
        assert set(model.estimates) == {"ada", "bob"}

    def test_one_students_data_never_touches_anothers_estimate(self, model):
        """No pooling across students in the default. This is the privacy boundary."""
        model.record("ada", "q0", "correct")
        before = dict(model.estimates["ada"])
        for i in range(12):
            model.record("bob", f"q{i}", "wrong")
        assert model.estimates["ada"] == before

    def test_observe_does_not_mutate_the_state_it_is_given(self):
        est = RaschEstimator()
        state = est.init()
        snapshot = {
            "global": {"mu": 0.0, "var": 1.0, "n": 0, "t": None},
            "labels": {},
        }
        est.observe(state, Response("a", "q", Outcome.CORRECT), Item("q", labels=("x",)))
        assert state == snapshot

    def test_state_is_json_serialisable(self, model):
        import json

        for i in range(6):
            model.record("ada", f"q{i}", "correct", at=float(i))
        assert json.loads(json.dumps(model.estimates["ada"])) == model.estimates["ada"]


class TestUnknownItems:
    def test_a_response_to_an_unknown_item_still_counts(self, model):
        model.record("ada", "not-in-the-bank", "correct")
        assert model.estimates["ada"]["global"]["n"] == 1

    def test_predicting_an_unknown_item_is_a_coin_flip(self, model):
        assert model.predict("ada", "not-in-the-bank") == pytest.approx(0.5)


class TestJointPosterior:
    """The global/label covariance is carried (#23); older states still work."""

    OLD_STATE = {  # the pre-#23 layout: no "cov" anywhere
        "global": {"mu": -0.4, "var": 0.5, "n": 6, "t": None},
        "labels": {
            "a": {"mu": -0.2, "var": 0.2, "n": 3, "t": None},
            "b": {"mu": 0.1, "var": 0.22, "n": 3, "t": None},
        },
    }

    def test_a_state_without_covariances_still_loads(self):
        est = RaschEstimator()
        item = Item("q", labels=("a", "b"), difficulty=0.5)
        # zero covariance is the mean-field state: the same prediction as before
        s, v = -0.4 + 0.5 * (-0.2 + 0.1), 0.5 + 0.25 * (0.2 + 0.22)
        expected = expit(s / (1 + 3.141592653589793 * v / 8) ** 0.5)
        assert est.predict(self.OLD_STATE, item) == pytest.approx(expected)
        assert est.mastery(self.OLD_STATE)["a"].skill.var == pytest.approx(0.7)
        new = est.observe(self.OLD_STATE, Response("s", "q", Outcome.WRONG), item)
        after = est.mastery(new)
        assert after["a"].loading < 0 and after["b"].loading < 0
        assert "cov" not in self.OLD_STATE["labels"]["a"]  # and nothing was mutated

    def test_a_state_with_marginal_covariances_still_loads(self):
        """The first #23 layout stored each label's (mu, var, cov); it reads unchanged,
        and a response then moves an off-item label exactly as that layout did."""
        est = RaschEstimator()
        state = {
            "global": {"mu": -0.4, "var": 0.5, "n": 6, "t": None},
            "labels": {
                "a": {"mu": -0.2, "var": 0.2, "n": 3, "t": None, "cov": -0.1},
                "b": {"mu": 0.1, "var": 0.22, "n": 3, "t": None, "cov": None},
            },
        }
        m = est.mastery(state)
        assert (m["a"].deviation.mu, m["a"].deviation.var) == pytest.approx((-0.2, 0.2))
        assert m["a"].loading == pytest.approx(-0.1 / 0.5**0.5)
        assert m["a"].skill.var == pytest.approx(0.5 + 0.2 - 0.2)
        assert m["b"].loading == 0.0  # None is the mean-field state, not an error
        new = est.observe(state, Response("s", "u", Outcome.WRONG), Item("u"))
        moved = new["global"]["mu"] - state["global"]["mu"]
        assert est.mastery(new)["a"].deviation.mu == pytest.approx(-0.2 - 0.1 / 0.5 * moved)

    def test_a_response_rewrites_only_the_labels_it_names(self):
        """O(labels on the item): every other label is stored as its regression on the
        global skill, which the update leaves exactly as it was."""
        est = RaschEstimator()
        state = est.init()
        for i in range(50):
            item = Item(f"q{i}", labels=(f"l{i}",), difficulty=0.5)
            response = Response("s", item.id, Outcome.WRONG, at=i * 9e4)
            state = est.observe(state, response, item)
        item = Item("q", labels=("l3",), difficulty=0.5)
        new = est.observe(state, Response("s", "q", Outcome.CORRECT, at=6e6), item)
        changed = {k for k in new["labels"] if new["labels"][k] is not state["labels"][k]}
        assert changed == {"l3"}
        assert est.mastery(new)["l7"].deviation.mu != est.mastery(state)["l7"].deviation.mu

    def test_re_expressing_the_frame_changes_nothing(self, monkeypatch):
        """Long forgetting re-expresses every label in a fresh frame now and then, for
        precision; the posterior it describes is the same."""
        import learny.tracing.estimators as estimators

        bank = {
            f"q{i}": Item(f"q{i}", labels=(f"l{i % 6}",), difficulty=0.5) for i in range(12)
        }
        rng = random.Random(3)
        rs = [
            Response(
                "s", f"q{rng.randrange(12)}", rng.choice(["correct", "wrong"]), at=k * 6e5
            )
            for k in range(300)
        ]

        def final(est):
            state = est.init()
            for r in rs:
                state = est.observe(state, r, bank[r.item])
            return state

        est = RaschEstimator(forget_per_week=0.5)
        default = final(est)
        assert default["global"]["frame"]["scale"] >= estimators._FRAME_FLOOR
        monkeypatch.setattr(estimators, "_FRAME_FLOOR", 0.5)  # re-expressed far more often
        often = final(est)
        a, b = est.mastery(default), est.mastery(often)
        for label in a:
            assert a[label].mu == pytest.approx(b[label].mu, abs=1e-9)
            assert a[label].skill.var == pytest.approx(b[label].skill.var, abs=1e-9)
            assert a[label].null_var == pytest.approx(b[label].null_var, abs=1e-9)

    def test_prediction_counts_the_covariance(self):
        """A negative global/label covariance narrows Var(global + label)."""
        est = RaschEstimator()
        item = Item("q", labels=("a",), difficulty=0.2)
        state = {
            "global": {"mu": 1.0, "var": 0.5, "n": 5, "t": None},
            "labels": {"a": {"mu": 0.0, "var": 0.2, "n": 5, "t": None}},
        }
        correlated = {**state, "labels": {"a": {**state["labels"]["a"], "cov": -0.15}}}
        assert est.predict(correlated, item) > est.predict(state, item) > 0.5

    def test_a_shortfall_one_label_cannot_explain_is_split_by_the_priors(self):
        """Global and label are not identified from one label's items; the joint
        posterior keeps their split at the prior ratio however much evidence arrives,
        where a mean-field update keeps moving it onto the label."""
        est = RaschEstimator()
        item = Item("q", labels=("a",), difficulty=0.5)
        state = est.init()
        for _ in range(40):
            state = est.observe(state, Response("s", "q", Outcome.WRONG), item)
        m = est.mastery(state)["a"]
        ratio = est.label_prior_var / (est.prior_var + est.label_prior_var)
        assert m.deviation.mu == pytest.approx(ratio * m.mu)
        # ... and the label's sd stays near its conditional prior: it is not identified
        assert m.deviation.var > 0.15

    def test_an_unlabelled_item_moves_the_labels_that_covary_with_the_global(self):
        est = RaschEstimator()
        state = est.observe(
            est.init(), Response("s", "q", Outcome.WRONG), Item("q", labels=("a",))
        )
        before = est.mastery(state)["a"]
        after = est.mastery(
            est.observe(state, Response("s", "u", Outcome.CORRECT), Item("u"))
        )["a"]
        assert after.deviation.mu != before.deviation.mu
        assert after.n == before.n  # moved, but not observed

    @pytest.mark.parametrize(
        "options",
        [
            {},
            {"gain": "elo"},
            {"conjunctivity": 3.0},
            {"guess": 0.2},
            {"forget_per_week": 0.5},
            {"update_difficulty": True},
        ],
        ids=lambda o: ",".join(o) or "default",
    )
    def test_every_option_keeps_a_valid_posterior(self, options):
        est = RaschEstimator(**options)
        bank = {
            f"q{i}": Item(
                f"q{i}",
                labels={f"l{i % 4}": 0.7, f"l{(i + 1) % 4}": 0.3} if i % 3 else (),
                difficulty=0.2 + 0.6 * (i % 5) / 4,
            )
            for i in range(20)
        }
        rng = random.Random(0)
        model = LearnerModel(items=bank, estimator=est, log={}, estimates={})
        for k in range(150):
            outcome = rng.choice(["correct", "wrong", "unanswered"])
            model.record("s", f"q{rng.randrange(20)}", outcome, at=k * 2 * 86400.0)
        state = model.estimates["s"]
        vg = state["global"]["var"]
        assert 0 < vg <= est.prior_var
        for m in est.mastery(state).values():
            assert m.deviation.var > 0 and m.loading**2 <= m.deviation.var + 1e-12
        live = state
        model.estimates.clear()
        model.replay()
        assert model.estimates["s"] == live
        assert 0.0 < model.predict("s", "q1") < 1.0


def test_a_one_step_frame_collapse_stores_the_item_labels_exactly(monkeypatch):
    """#27: the item's labels were stored in the collapsed frame (scale ~4e-7) and only
    then re-expressed, which cost ~1e-7 of precision where the docs promise ~1e-12."""
    import learny.tracing.estimators as estimators

    est = RaschEstimator(forget_per_week=0.5)
    year = 365 * 24 * 3600.0
    state = {
        "global": {
            "mu": 0.3, "var": 4e-5, "n": 100_000, "t": 0.0,
            "frame": {"scale": 0.0101, "resid": 0.02, "shift": 0.01},
        },
        "labels": {
            "a": {"slope": 2.0, "resid_var": 0.3, "offset": 0.1, "n": 4, "t": 0.0},
            "b": {"slope": -1.0, "resid_var": 0.2, "offset": 0.0, "n": 2, "t": 0.0},
        },
    }
    # Every store of an update the step computed, as opposed to a re-expression of a
    # regression read back from the state.
    stored, read_back = [], []
    real_store, real_regression = estimators._Frame.store, estimators._regression

    def recording_store(frame, beta, cond_var, offset):
        stored.append((beta, cond_var, offset))
        return real_store(frame, beta, cond_var, offset)

    def recording_regression(*args):
        read_back.append(out := real_regression(*args))
        return out

    monkeypatch.setattr(estimators._Frame, "store", recording_store)
    monkeypatch.setattr(estimators, "_regression", recording_regression)
    item = Item("q", labels=("a",), difficulty=0.5)
    new = est.observe(state, Response("s", "q", Outcome.CORRECT, at=2 * year), item)

    frame = estimators._Frame.of(new["global"])
    assert frame == estimators._Frame(), "the collapsed frame should have been replaced"
    # The regression the update computed for "a" is the one stored, to the last bits.
    (intended,) = [args for args in stored if args not in read_back]
    read = real_regression(new["labels"]["a"], frame, None)
    assert read == pytest.approx(intended, rel=1e-12, abs=1e-15)


def test_a_covariance_label_in_a_framed_state_follows_the_global_skill():
    """#27: a ``(mu, var, cov)`` label next to a framed global entry (a hand-made or
    merged state) was never converted, so it stayed put when the global skill moved."""
    est = RaschEstimator()
    state = {
        "global": {
            "mu": 0.0, "var": 0.5, "n": 10, "t": None,
            "frame": {"scale": 1.0, "resid": 0.0, "shift": 0.0},
        },
        "labels": {
            "carried": {"mu": 0.2, "var": 0.4, "cov": 0.3, "n": 3, "t": None},
            "named": {"slope": 0.0, "resid_var": 0.5, "offset": 0.0, "n": 1, "t": None},
        },
    }
    item = Item("q", labels=("named",), difficulty=0.5)
    new = est.observe(state, Response("s", "q", Outcome.CORRECT), item)
    assert "slope" in new["labels"]["carried"], "the mixed-form label was not converted"
    before = est.mastery(state)["carried"].deviation
    after = est.mastery(new)["carried"].deviation
    moved = new["global"]["mu"] - state["global"]["mu"]
    assert moved > 0.01
    # Cov 0.3 over var 0.5: the label moves with the global skill, by beta = 0.6.
    assert after.mu - before.mu == pytest.approx(0.6 * moved, rel=1e-6)


def test_response_weight_scales_evidence():
    est = RaschEstimator()
    item = Item('q1')
    full = Response('a', 'q1', Outcome.CORRECT)
    half = Response('a', 'q1', Outcome.CORRECT, meta={'weight': 0.5})
    zero = Response('a', 'q1', Outcome.CORRECT, meta={'weight': 0})
    assert est.observe(est.init(), zero, item) == est.init()
    s_full = est._likelihood(full, item, 0.0, 1.0)
    s_half = est._likelihood(half, item, 0.0, 1.0)
    assert s_half.gradient == pytest.approx(0.5 * s_full.gradient)
    assert s_half.information == pytest.approx(0.5 * s_full.information)
