"""KiCad import tests. tests/data/ifa_board.kicad_pcb is the printed inverted-F
template laid out in KiCad on a taller 4-layer board, with a regulator and a
VCC track below the antenna region that the crop should leave out."""
import os

import numpy as np
import pytest

from necnext.ems import kicad_import as KI
from necnext.ems import mesh, model
from necnext.engines import EmsEngine, SweepRequest
from necnext.engines.ems import find_openems

BOARD = os.path.join(os.path.dirname(__file__), "data", "ifa_board.kicad_pcb")
CROP = (85, 80, 115, 120)        # KiCad mm, the antenna region and 32 mm of ground


def imported(**kw):
    kw.setdefault("crop", CROP)
    kw.setdefault("ports", [KI.PortSpec("gap", "TP1.1", "TP1.2")])
    return KI.import_board(BOARD, KI.ImportOptions(**kw))


def test_board_info():
    info = KI.board_info(BOARD)
    assert info.copper == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    assert [round(d.thickness, 3) for d in info.dielectrics] == [0.2, 1.2, 0.2]
    assert info.nets == ["ANT", "GND", "VCC"]
    assert info.outline == (85.0, 80.0, 115.0, 150.0)
    labels = [p[0] for p in info.pads]
    assert labels == ["TP1.1", "TP1.2", "U1.1", "U1.2", "U1.3"]


def test_crop_and_stackup():
    r = imported()
    d = r.design
    assert d["board"] == {"width": "30", "length": "40", "x": "0", "y": "0"}
    # empty inner layers dropped, the three dielectrics merged into one 1.6 mm layer
    assert len(d["layers"]) == 1
    assert float(d["layers"][0]["thickness"]) == pytest.approx(1.6)
    assert float(d["layers"][0]["eps_r"]) == pytest.approx(4.3)
    nets = {m["net"] for m in d["metals"]}
    assert nets == {"ANT", "GND"}                  # the VCC parts are outside the crop
    rects = {m["name"]: tuple(float(m[k]) for k in ("x", "y", "w", "l")) for m in d["metals"]}
    # tracks keep KiCad's round end caps as square ends (w/2 past each end)
    assert rects["F.Cu ANT 2"] == pytest.approx((-13 + 20.73 / 2 - 0.5, 17, 20.73, 1))
    assert rects["F.Cu GND 4"] == pytest.approx((0, -4, 30, 32))   # the pour, clipped by the crop
    assert len(d["vias"]) == 5 and all(v["from"] == 0 and v["to"] == 1 for v in d["vias"])
    assert r.counts["clipped"] == 2
    s = model.evaluate_design(d)
    lo, hi = s.bounds()
    assert lo == pytest.approx((-15, -20, 0)) and hi == pytest.approx((15, 20, 1.6))


def test_gap_port_between_pads():
    p = imported().design["ports"][0]
    assert p["dir"] == "y" and float(p["gap"]) == pytest.approx(1.0)
    assert (float(p["x"]), float(p["y"])) == pytest.approx((-9, 12.5))
    assert p["level"] == 1


def test_pad_port_to_ground_below():
    r = KI.import_board(BOARD, KI.ImportOptions(ports=[KI.PortSpec("pad", "U1.1")]))
    p = r.design["ports"][0]
    assert p["dir"] == "z" and p["from"] == 0 and p["to"] == 1
    assert not any("no GND copper" in w for w in r.warnings)
    # TP1.1 sits over the antenna keep-out, so it falls back to the bottom with a warning
    r = imported(ports=[KI.PortSpec("pad", "TP1.1")])
    assert any("no GND copper" in w for w in r.warnings)


def test_whole_board_keeps_hole_and_far_parts():
    r = KI.import_board(BOARD, KI.ImportOptions(ports=[KI.PortSpec("pad", "U1.1")]))
    d = r.design
    assert {m["net"] for m in d["metals"]} == {"ANT", "GND", "VCC"}
    top_gnd = [m for m in d["metals"] if m["net"] == "GND" and m["level"] == 1 and m["shape"] == "polygon"]
    assert top_gnd, "the pour with a hole stays a (fractured) polygon"
    assert d["source"]["crop"] == [85.0, 80.0, 115.0, 150.0]


def test_keep_empty_layers():
    d = imported(drop_empty_layers=False).design
    assert len(d["layers"]) == 3
    assert d["vias"][0]["from"] == 0 and d["vias"][0]["to"] == 3


def test_no_copper_in_crop():
    with pytest.raises(KI.ImportError_):
        KI.import_board(BOARD, KI.ImportOptions(crop=(200, 200, 210, 210)))


def test_clip_and_rect():
    sq = [(0, 0), (10, 0), (10, 10), (0, 10)]
    c = KI._dedupe(KI.clip(sq, (5, -1, 20, 20)))
    assert KI.as_rect(c) == (5, 0, 10, 10)
    tri = [(0, 0), (10, 0), (0, 10)]
    assert KI.as_rect(KI._dedupe(KI.clip(tri, (0, 0, 8, 8)))) is None


def test_sublayers_and_footprint_copper(tmp_path):
    p = tmp_path / "t.kicad_pcb"
    p.write_text('''(kicad_pcb (version 20240108) (generator "pcbnew")
  (general (thickness 1.0))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup (stackup
    (layer "F.Cu" (type "copper") (thickness 0.035))
    (layer "dielectric 1" (type "core") (thickness 0.5) (material "FR4") (epsilon_r 4)
       addsublayer (thickness 0.5) (material "PTFE") (epsilon_r 2) (loss_tangent 0.001))
    (layer "B.Cu" (type "copper") (thickness 0.035))))
  (net 0 "") (net 1 "GND")
  (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1)) (layer "Edge.Cuts"))
  (zone (net 1) (net_name "GND") (layer "B.Cu") (filled_polygon (layer "B.Cu")
    (pts (xy 0 0) (xy 20 0) (xy 20 20) (xy 0 20))))
  (footprint "Ant:Loop" (layer "F.Cu") (at 10 10)
    (property "Reference" "AE1" (at 0 0 0) (layer "F.SilkS"))
    (fp_poly (pts (xy -5 -1) (xy 5 -1) (xy 5 1) (xy -5 1)) (stroke (width 0)) (fill solid) (layer "F.Cu"))
    (pad "1" smd rect (at -6 0) (size 1 1) (layers "F.Cu") (net 1 "GND")))
)''')
    d = KI.import_board(str(p), KI.ImportOptions(ports=[KI.PortSpec("pad", "AE1.1")])).design
    er = float(d["layers"][0]["eps_r"])
    assert er == pytest.approx(1.0 / (0.5 / 4 + 0.5 / 2), rel=1e-3)      # series: fields cross both sublayers
    assert float(d["layers"][0]["tan_d"]) == pytest.approx((0.5 * 0.02 + 0.5 * 0.001) / 1.0, rel=1e-3)
    graphics = [m for m in d["metals"] if m["net"] == "" and m["level"] == 1]
    assert len(graphics) == 1 and graphics[0]["shape"] == "rect"
    assert float(graphics[0]["w"]) == pytest.approx(10)


def test_mesh_is_reasonable():
    s = model.evaluate_design(imported().design)
    m = mesh.build(s)
    assert m.cells < 400_000


@pytest.mark.skipif(not find_openems(), reason="openEMS not installed")
def test_imported_ifa_runs():
    d = imported(mesh="coarse", f_start=1715, f_stop=3185).design
    r = EmsEngine().sweep(d, SweepRequest(1715, 3185, 101))
    s11 = np.array([abs((f.z - 50) / (f.z + 50)) for f in r.freqs])
    k = int(np.argmin(s11))
    # the arm is 20.7 mm with KiCad's round ends (the template's 19.7 mm flat-ended arm
    # tunes to 2.45 GHz); this board resonates near 2.36 GHz
    assert 2300 < r.freqs[k].freq < 2420
    assert 20 * np.log10(s11[k]) < -10
