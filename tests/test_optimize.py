"""Optimizer and tuner on NEC2c designs, and the engine-neutral optimizer itself."""
import json
import os

import numpy as np
import pytest

from necnext import optimize as O
from necnext.deck import Deck, Ground
from necnext.engine import FreqResult, Source, find_nec2c
from necnext.engines import NecEngine

needs_nec = pytest.mark.skipif(not find_nec2c(), reason="nec2c not installed")
EXAMPLES = os.path.join(os.path.dirname(__file__), "..", "necnext", "examples")

FAN = """CM Fan dipole for 20 m and 15 m
CE
SY h=10, L20=4.6, L15=3.7, sp=1.0 ' arm lengths
GW 1 1 0 -0.05 h 0 0.05 h 0.001
GW 2 21 0 0.05 h 0 L20 h 0.001
GW 3 21 0 -0.05 h 0 -L20 h 0.001
GW 4 15 0 0.05 h sp L15 h 0.001
GW 5 15 0 -0.05 h sp -L15 h 0.001
GE 0
EX 0 1 1 0 1 0
EN
"""


class Bowl(O.Model):
    """A model with no engine: 'SWR' is a bowl round x = 3, y = -2."""
    kind = "test"

    def __init__(self):
        super().__init__({"x": 0.0, "y": 0.0}, None)

    def variables(self):
        return ["x", "y"]

    def values(self, design=None):
        return dict(design or self.design)

    def with_values(self, vals):
        return {**self.design, **vals}

    def set_values(self, vals):
        self.design.update(vals)

    def freq_range(self):
        return (10.0, 20.0)

    def sweep(self, design, f_lo, f_hi, steps):
        r = 1 + (design["x"] - 3) ** 2 + (design["y"] + 2) ** 2      # SWR = r for z = 50 r
        out = []
        for f in np.linspace(f_lo, f_hi, steps):
            fr = FreqResult(freq=float(f))
            fr.sources.append(Source(1, 1, 1, 1, complex(50 * r, 0), 0))
            out.append(fr)
        return out


def test_nelder_mead_finds_the_bowl():
    m = Bowl()
    best, hist = O.optimize(m, [O.VarRange("x", -5, 5), O.VarRange("y", -5, 5)],
                            [O.Goal("swr", 10, 20, 1.01)], max_evals=300)
    assert best.goals[0].met
    assert best.values["x"] == pytest.approx(3, abs=0.2) and best.values["y"] == pytest.approx(-2, abs=0.2)


def test_limits_are_respected():
    m = Bowl()
    best, hist = O.optimize(m, [O.VarRange("x", -5, 1), O.VarRange("y", -5, 5)],
                            [O.Goal("swr", 10, 20, 1.01)], max_evals=200)
    assert all(-5 <= e.values["x"] <= 1 for e in hist)
    assert best.values["x"] == pytest.approx(1, abs=0.05)       # pinned at the limit nearest the optimum
    assert not best.goals[0].met


def test_goal_checks():
    with pytest.raises(O.OptimizeError):
        O.optimize(Bowl(), [], [O.Goal("swr", 10, 20)])
    with pytest.raises(O.OptimizeError):
        O.optimize(Bowl(), [O.VarRange("x", 1, 0)], [O.Goal("swr", 10, 20)])
    assert "SWR ≤ 2" in O.Goal("swr", 14, 14.35, 2).label()


def test_deck_variables_rewrite_keeps_the_rest():
    m = O.DeckModel(FAN, None)
    assert m.variables() == ["h", "L20", "L15", "sp"]
    text = m.with_values({"L20": 5.0})
    assert "SY h=10, L20=5, L15=3.7, sp=1.0 ' arm lengths" in text
    assert Deck(text).symbols["L20"] == 5.0
    assert text.splitlines()[3:] == FAN.splitlines()[3:]


@needs_nec
def test_fan_dipole_two_bands():
    m = O.DeckModel(FAN, NecEngine, Ground("free"), (13, 22))
    goals = [O.Goal("swr", 14.0, 14.35, 2.0), O.Goal("swr", 21.0, 21.45, 2.0)]
    c0, g0 = O.evaluate_goals(m, m.design, goals)
    assert not any(g.met for g in g0)
    best, hist = O.optimize(m, O.default_ranges(m, ["L20", "L15", "sp"], 0.3), goals, max_evals=250)
    assert all(g.met for g in best.goals), [g.value for g in best.goals]
    assert best.cost == 0


@needs_nec
def test_yagi_builder_improves():
    d = json.load(open(os.path.join(EXAMPLES, "03 Yagi 3-element 20m.nnx")))
    m = O.BuilderModel(d, NecEngine, Ground("free"), 14.7, 14.15, (13.9, 14.7))
    goals = [O.Goal("swr", 14.0, 14.35, 1.5), O.Goal("gain", 14.175, target=8.0), O.Goal("fb", 14.175, target=20)]
    c0, _ = O.evaluate_goals(m, m.design, goals)
    best, hist = O.optimize(m, O.default_ranges(m, ["refl", "de", "dir", "s1", "s2"], 0.1), goals, max_evals=120)
    assert best.cost < 0.5 * c0
    assert d["variables"][1][0] == "refl" and m.with_values(best.values)["variables"][0] == ["h", "15"]


@needs_nec
def test_tune_nec_dipole():
    d = json.load(open(os.path.join(EXAMPLES, "01 Half-wave dipole 20m.nnx")))
    m = O.BuilderModel(d, NecEngine, Ground("free"), 14.6, 14.2, (13.0, 15.5))
    rows = O.tune(m, "len", 14.2)
    assert abs(rows[-1].f_res - 14.2) / 14.2 < 0.003
    assert len(rows) <= 5


def test_integer_variable_takes_whole_numbers():
    """x is a whole number only: the bowl's centre x = 3 is still found, and no
    fractional x is ever tried; y stays continuous."""
    m = Bowl()
    m.design.update(x=0.0, y=0.0)
    ranges = [O.VarRange("x", -0.4, 7.6, integer=True), O.VarRange("y", -5, 5)]
    best, hist = O.optimize(m, ranges, [O.Goal("swr", 10, 20, 1.2)], max_evals=200)
    assert all(float(ev.values["x"]).is_integer() for ev in hist)
    assert all(0 <= ev.values["x"] <= 7 for ev in hist)
    assert best.values["x"] == 3.0
    assert best.goals[0].met
    # each whole-number design runs once
    keys = [tuple(ev.values.values()) for ev in hist]
    assert len(keys) == len(set(keys))


def test_integer_range_without_a_whole_number():
    with pytest.raises(O.OptimizeError):
        O.optimize(Bowl(), [O.VarRange("x", 0.2, 0.8, integer=True)], [O.Goal("swr", 10, 20, 2)])


def test_transformer_ratio_takes_variables():
    """1:n, n alone and k*k all give the same transformer, so the optimizer can change it."""
    from necnext import builder as B
    d = B.load(os.path.join(EXAMPLES, "08 End-fed half-wave 40m.nnx"))
    d["variables"] += [["n", "49"], ["k", "7"]]
    feed = next(it for el in d["elements"] for it in el["items"] if it.get("ratio"))
    nts = []
    for r in ("1:49", "1:n", "n", "k*k"):
        feed["ratio"] = r
        nt = [ln.split("'")[0] for ln in B.generate(d, 7.3).deck_text.splitlines() if ln.startswith("NT")]
        nts.append(nt)
    assert all(nt == nts[0] for nt in nts) and nts[0]
    m = O.BuilderModel(d, None, None, f_max=7.3, f_center=7.15, f_range=(7.0, 7.3))
    assert "k" in m.variables()


def test_scientific_notation_and_si_prefixes():
    from necnext.deck import evaluate, split_unit
    s = {"x2": 5.0, "k": 2.0, "n": 3.0}
    for text, want in (("1.5e-6", 1.5e-6), ("1.5u", 1.5e-6), ("10k", 1e4), ("2.2M", 2.2e6), ("4.7uH", 4.7e-6),
                       ("2*4.7uH", 9.4e-6), ("1.5e-6*2", 3e-6), ("x2*2", 10.0), ("k*k", 4.0), ("3k*n", 9e3),
                       ("26pF", 2.6e-11), ("2*12in", 0.6096)):
        assert evaluate(text, s) == pytest.approx(want), text
    assert split_unit("10k") == (10.0, "k", 1e3)
