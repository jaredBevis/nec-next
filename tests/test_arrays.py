"""Several ports: phase as time delay, active impedance per port, S parameters, Touchstone."""
import os
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from necnext.engine import pattern_metrics
from necnext.ems import csx, mesh, model, results
from necnext.ems.templates import patch_array
from necnext.engines import EmsEngine, SweepRequest
from necnext.engines.ems import find_openems


def test_phase_becomes_relative_delay(tmp_path):
    d = patch_array()
    d["variables"]["dphi"] = "90"
    s = model.evaluate_design(d)
    path = str(tmp_path / "m.xml")
    info = csx.write_model(s, mesh.build(s), path)
    root = ET.parse(path).getroot()
    delays = {e.get("Name"): float(e.get("Delay")) for e in root.iter("Excitation") if e.get("Name")}
    f0 = info["f0"]
    # port 2 leads by 90 degrees, so port 1 is the one delayed, by a quarter period
    assert delays["port_excite_2"] == 0
    assert delays["port_excite_1"] == pytest.approx(0.25 / f0)
    # driving one port alone has no delay and no second excitation
    csx.write_model(s, mesh.build(s), path, excite_port=1)
    names = [e.get("Name") for e in ET.parse(path).getroot().iter("Excitation") if e.get("Name")]
    assert names == ["port_excite_2"]


def test_touchstone_layout(tmp_path):
    f = [1000.0, 2000.0]
    S = np.zeros((2, 2, 2), dtype=complex)
    S[0, 0] = 0.5
    S[1, 0] = 0.1j          # S21
    S[0, 1] = 0.2           # S12
    S[1, 1] = -0.5
    p = tmp_path / "x.s2p"
    results.write_touchstone(str(p), f, S, 50, "two ports")
    lines = [l for l in p.read_text().splitlines() if not l.startswith("!")]
    assert lines[0] == "# MHz S MA R 50"
    v = [float(x) for x in lines[1].split()]
    # freq, S11, S21, S12, S22 (column-major for 2-ports)
    assert v[0] == 1000 and v[1] == 0.5 and v[3] == pytest.approx(0.1) and v[4] == pytest.approx(90)
    assert v[5] == pytest.approx(0.2) and v[7] == pytest.approx(0.5) and abs(v[8]) == pytest.approx(180)
    S3 = np.zeros((3, 3, 1), dtype=complex)
    results.write_touchstone(str(tmp_path / "x.s3p"), [1000.0], S3, 50)
    body = [l for l in (tmp_path / "x.s3p").read_text().splitlines() if not l.startswith(("!", "#"))]
    assert len(body) == 3          # one line per row for 3 ports


@pytest.mark.skipif(not find_openems(), reason="openEMS not installed")
def test_array_steers_and_couples():
    out = {}
    for dphi in ("0", "90"):
        d = patch_array()
        d["variables"]["dphi"] = dphi
        d["sim"]["mesh"] = "coarse"
        s = model.evaluate_design(d)
        r = EmsEngine().sweep(d, SweepRequest(s.f_start, s.f_stop, 101, pattern_freq=2450))
        out[dphi] = (pattern_metrics(r.extra["pattern"].freqs[0].pattern), r)
    m0, r0 = out["0"]
    m90, r90 = out["90"]
    assert m0["elev"] >= 85                                  # broadside
    assert 60 <= m90["elev"] <= 80                           # tilted 10 to 30 degrees
    assert 240 <= m90["phi"] <= 300                          # away from the leading element at +y
    # each port reports its own active impedance; with equal phases they match
    k = 50
    z1, z2 = r0.freqs[k].sources[0].z, r0.freqs[k].sources[1].z
    assert abs(z1 - z2) < 0.5
    z1, z2 = r90.freqs[k].sources[0].z, r90.freqs[k].sources[1].z
    assert abs(z1 - z2) > 1
    d = patch_array()
    d["sim"]["mesh"] = "coarse"
    s = model.evaluate_design(d)
    f, S, _ = EmsEngine().s_params(d, s.f_start, s.f_stop, 51)
    assert np.max(np.abs(S[0, 1] - S[1, 0])) < 1e-3          # reciprocal
    k = int(np.argmin(np.abs(np.asarray(f) - 2400)))
    assert -35 < 20 * np.log10(abs(S[1, 0, k])) < -15        # H-plane coupling at half a wavelength
