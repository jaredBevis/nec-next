"""Parameterizing imported features and tuning a parameter to a target frequency."""
import numpy as np
import pytest

from necnext.engine import FreqResult, Geometry, RunResult, Source
from necnext.engines.base import Engine
from necnext.ems import model, tune


def arm_design():
    d = model.new_solid("t")
    d["layers"] = [{"name": "a", "thickness": "1", "eps_r": "4"}]
    d["metals"] = [{"name": "arm", "level": 1, "shape": "rect", "x": "5", "y": "2", "w": "10", "l": "1"}]
    d["ports"] = [{"name": "p", "x": "0", "y": "0"}]
    d["sim"].update({"f_start": "1000", "f_stop": "4000"})
    return d


def test_anchor_keeps_a_side_fixed():
    d = arm_design()
    d["metals"][0].update(anchor="w", x="0")
    assert model.evaluate_design(d).metals[0].rect == pytest.approx((0, 1.5, 10, 2.5))
    d["metals"][0]["w"] = "12"
    assert model.evaluate_design(d).metals[0].rect == pytest.approx((0, 1.5, 12, 2.5))
    d["metals"][0].update(anchor="ne", x="0", y="0")
    assert model.evaluate_design(d).metals[0].rect == pytest.approx((-12, -1, 0, 0))
    d["metals"][0]["anchor"] = "q"
    with pytest.raises(model.ModelError):
        model.evaluate_design(d)


def test_parameterize_keeps_geometry():
    d = arm_design()
    before = model.evaluate_design(d).metals[0].rect
    model.parameterize(d, 0, "w", "w", "La")
    assert d["variables"] == {"La": "10"}
    assert d["metals"][0]["w"] == "La" and d["metals"][0]["anchor"] == "w"
    assert model.evaluate_design(d).metals[0].rect == pytest.approx(before)
    d["variables"]["La"] = "15"
    assert model.evaluate_design(d).metals[0].rect == pytest.approx((0, 1.5, 15, 2.5))   # west end stays
    model.parameterize(d, 0, "l", "n", "Wa")
    assert d["metals"][0]["anchor"] == "nw"
    assert model.evaluate_design(d).metals[0].rect == pytest.approx((0, 1.5, 15, 2.5))
    with pytest.raises(model.ModelError):
        model.parameterize(d, 0, "w", "w", "La")          # name taken
    with pytest.raises(model.ModelError):
        model.parameterize(d, 0, "w", "x", "Lb")          # bad end


class FakeEngine(Engine):
    """A series RLC whose resonance is 25000 / La MHz (La in mm)."""
    name = "fake"

    def sweep(self, design, req):
        la = model.evaluate_design(design).symbols["La"]
        f0 = 25000.0 / la
        out = []
        for f in np.linspace(req.f_start, req.f_stop, req.steps):
            x = 300 * (f / f0 - f0 / f)
            fr = FreqResult(freq=float(f))
            fr.sources.append(Source(tag=1, seg=0, voltage=1, current=1, z=complex(50, x), power=0))
            out.append(fr)
        return RunResult(out, Geometry(), "")


def test_resonance_finder():
    rr = FakeEngine().sweep({**arm_design(), "variables": {"La": "10"}}, tune.SweepRequest(1000, 4000, 301))
    f, db, bw, z = tune.resonance(rr.freqs)
    assert f == pytest.approx(2500, abs=5)
    assert db < -30 and bw > 0


def test_tune_reaches_target():
    d = arm_design()
    model.parameterize(d, 0, "w", "w", "La")
    rows = tune.tune(d, "La", 2000, FakeEngine)
    assert abs(rows[-1].f_res - 2000) / 2000 < 0.003
    assert rows[-1].value == pytest.approx(12.5, rel=0.01)
    assert len(rows) <= 4


def test_sweep_values():
    d = arm_design()
    model.parameterize(d, 0, "w", "w", "La")
    rows = tune.sweep_values(d, "La", [8, 10, 12.5], FakeEngine)
    assert [round(r.f_res) for r in rows] == pytest.approx([3125, 2500, 2000], abs=10)
    assert tune.best(rows, 2400).value == 10
