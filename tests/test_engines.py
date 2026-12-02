"""Engine interface tests: the NEC2c engine must give the same results as the old direct path."""
import glob, os
import numpy as np
import pytest
from necnext.deck import Deck, Ground, build_pattern_deck, build_sweep_deck
from necnext.engine import Runner, find_nec2c
from necnext.engines import EngineError, NecEngine, PatternRequest, SweepRequest, engine_for

EX = os.path.join(os.path.dirname(__file__), "..", "necnext", "examples")
needs_nec = pytest.mark.skipif(not find_nec2c(), reason="nec2c not installed")


def test_engine_for_deck_is_nec():
    assert engine_for(Deck("GW 1 5 0 0 0 0 0 1 1mm\n")) is NecEngine


def test_engine_for_unknown_model():
    with pytest.raises(EngineError):
        engine_for(object())


def test_nec_unavailable_message(monkeypatch):
    import necnext.engines.nec as nec
    monkeypatch.setattr(nec, "find_nec2c", lambda *_: None)
    ok, why = NecEngine.available("/nonexistent/nec2c")
    assert ok is False and "nec2c" in why


@needs_nec
@pytest.mark.parametrize("fn", sorted(glob.glob(os.path.join(EX, "*.nec"))))
def test_engine_matches_direct_runner(fn):
    d = Deck(open(fn).read())
    lo, hi, _ = d.frequency_hint()
    g = Ground("real")
    old = Runner().run(build_sweep_deck(d, g, lo, hi, 5, False))
    new = NecEngine().sweep(d, SweepRequest(lo, hi, 5, False, 10.0, g))
    assert np.allclose([f.z for f in old.freqs], [f.z for f in new.freqs])
    f0 = (lo + hi) / 2
    po = Runner().run(build_pattern_deck(d, Ground("free"), f0, 10))
    pn = NecEngine().pattern(d, PatternRequest(f0, 10, Ground("free")))
    assert np.allclose(po.freqs[0].pattern.total, pn.freqs[0].pattern.total)
    assert len(NecEngine().geometry(d).geometry.segments) == len(new.geometry.segments)


@needs_nec
def test_bad_deck_raises_engine_error():
    with pytest.raises(EngineError):
        NecEngine().geometry(Deck("GW 1 0 0 0 0 0 0 0 0\n"))
