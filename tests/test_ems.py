"""openEMS engine tests. The model/mesh/XML tests need nothing installed; the
simulation test runs only when openEMS is found (set OPENEMS_INSTALL_PATH)."""
import math
import os
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from necnext.ems import csx, mesh, model
from necnext.engines import EmsEngine, EngineError, PatternRequest, SweepRequest, engine_for
from necnext.engines.ems import find_openems


def patch_design(mesh_q="coarse"):
    d = model.new_solid("patch")
    d["variables"] = {"W": "32", "L": "40", "h": "1.524mm"}
    d["layers"] = [{"name": "RO4003C", "thickness": "h", "eps_r": "3.38", "tan_d": "0.0027"}]
    d["metals"] = [{"name": "Ground", "level": 0, "shape": "rect", "x": "0", "y": "0", "w": "60", "l": "60"},
                   {"name": "Patch", "level": 1, "shape": "rect", "x": "0", "y": "0", "w": "W", "l": "L"}]
    d["ports"] = [{"name": "Feed", "x": "-6", "y": "0", "from": 0, "to": 1, "R": "50"}]
    d["sim"].update({"f_start": "1500", "f_stop": "3500", "mesh": mesh_q})
    return d


def test_units_and_variables():
    s = model.evaluate_design(patch_design())
    assert s.layers[0].z1 == pytest.approx(1.524)
    assert s.metals[1].rect == pytest.approx((-16, -20, 16, 20))
    assert s.ports[0].a[2] == 0 and s.ports[0].b[2] == pytest.approx(1.524) and s.ports[0].ny == 2


def test_inch_suffix():
    d = patch_design()
    d["variables"]["W"] = "1.25in"
    s = model.evaluate_design(d)
    assert s.metals[1].rect[2] - s.metals[1].rect[0] == pytest.approx(31.75)


def test_model_errors():
    d = patch_design()
    d["ports"] = []
    with pytest.raises(model.ModelError):
        model.evaluate_design(d)
    d = patch_design()
    d["metals"][1]["level"] = 5
    with pytest.raises(model.ModelError):
        model.evaluate_design(d)


def test_track_becomes_rects_and_stadiums():
    d = patch_design()
    d["metals"].append({"name": "T", "level": 1, "shape": "track", "width": "2",
                        "points": [["0", "0"], ["10", "0"], ["20", "10"]]})
    s = model.evaluate_design(d)
    t = [m for m in s.metals if m.name.startswith("T ")]
    assert t[0].rect == pytest.approx((0, -1, 10, 1)) and t[1].rect is None and len(t[1].points) > 8


def test_mesh_grading_and_limits():
    s = model.evaluate_design(patch_design("normal"))
    m = mesh.build(s)
    for ax in (m.x, m.y, m.z):
        d = np.diff(ax)
        assert np.all(d > 0)
        r = np.maximum(d[1:] / d[:-1], d[:-1] / d[1:])
        assert r.max() < 2.0
        assert d.max() <= m.res_air * 1.06
    # at least four cells across the substrate
    z = m.z[(m.z >= 0) & (m.z <= 1.524 + 1e-9)]
    assert len(z) >= 5
    # the patch edge carries the thirds rule
    assert np.any(np.isclose(m.x, -16 + m.res_sub / 9, atol=1e-6))
    assert m.cells < 2_000_000


def test_xml_is_wellformed(tmp_path):
    s = model.evaluate_design(patch_design())
    m = mesh.build(s)
    info = csx.write_model(s, m, str(tmp_path / "m.xml"), [2.4e9])
    root = ET.parse(tmp_path / "m.xml").getroot()
    assert root.tag == "openEMS"
    names = [p.get("Name") for p in root.find("ContinuousStructure/Properties")]
    for n in ("metal", "port_resist_1", "port_excite_1", "port_ut1", "port_it1", "nf2ff_E", "nf2ff_H"):
        assert n in names
    assert len(root.find("ContinuousStructure/RectilinearGrid/XLines").text.split(",")) == len(m.x)
    assert info["ports"][0]["driven"]
    csx.write_nf2ff_job(str(tmp_path / "n.xml"), [2.4e9], [0, 90], [0, 90], [0, 0, 0], "o.h5")
    j = ET.parse(tmp_path / "n.xml").getroot()
    assert j.tag == "nf2ff" and len(j.findall("Planes")) == 6
    assert float(j.find("theta").text.split(",")[1]) == pytest.approx(math.pi / 2)


def test_engine_selection_and_unavailable(tmp_path):
    assert engine_for(patch_design()) is EmsEngine
    ok, why = EmsEngine.available(str(tmp_path))
    assert not ok and "openEMS" in why
    with pytest.raises(EngineError):
        EmsEngine(str(tmp_path)).sweep(patch_design(), SweepRequest(1500, 3500, 11))


def test_geometry_without_openems(tmp_path):
    g = EmsEngine(str(tmp_path)).geometry(patch_design()).geometry
    kinds = [so["kind"] for so in g.solids]
    assert kinds.count("box") == 1 and kinds.count("sheet") == 2 and kinds.count("port") == 1
    lo, hi = g.bounds()
    assert hi[0] == pytest.approx(0.03)


@pytest.mark.skipif(not find_openems(), reason="openEMS not installed")
def test_patch_resonance_and_pattern():
    eng = EmsEngine()
    d = patch_design("coarse")
    res = eng.sweep(d, SweepRequest(1500, 3500, 81, pattern_freq=2450))
    s11 = [abs((f.z - 50) / (f.z + 50)) for f in res.freqs]
    k = int(np.argmin(s11))
    f_res = res.freqs[k].freq
    # cavity model: W = 32 mm on eps_r 3.38, h = 1.524 mm resonates near 2.5 GHz
    assert 2200 < f_res < 2750, f_res
    assert 20 * math.log10(s11[k]) < -6
    pat = res.extra["pattern"].freqs[0]
    gmax = float(np.max(pat.pattern.total))
    assert 3.0 < gmax < 9.5, gmax          # a patch is roughly 5 to 8 dBi
    assert 50 < pat.efficiency <= 101
    # the pattern call at the same frequency reuses the run (nf2ff only)
    p2 = eng.pattern(d, PatternRequest(2450, 10, f_range=(1500, 3500)))
    assert p2.freqs[0].pattern.total.shape == (19, 37)
