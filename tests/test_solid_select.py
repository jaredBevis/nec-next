"""3D picking and the src links between solids and the design lists."""
import numpy as np

from necnext.ems.model import evaluate_design
from necnext.ems.templates import printed_ifa, probe_patch
from necnext.engines.ems import solid_geometry
from necnext.ui.view3d import pick_solid


def top_view(pts):
    """Orthographic view from above: screen x = x, screen y = -y (in mm), nearness = z."""
    p = np.atleast_2d(np.asarray(pts, float)) * 1e3
    return p[:, 0], -p[:, 1], p[:, 2]


def test_src_links_every_solid():
    d = printed_ifa()
    g = solid_geometry(evaluate_design(d))
    for so in g.solids:
        key, row = so["src"]
        assert 0 <= row < len(d[key])
    # a track gives several metals that all point at its one row
    assert {tuple(s["src"]) for s in g.solids if s["kind"] == "sheet"} == {("metals", i) for i in range(len(d["metals"]))}


def test_pick_order():
    d = probe_patch()
    g = solid_geometry(evaluate_design(d))
    names = [m["name"] for m in d["metals"]]
    patch, ground = names.index("Patch"), names.index("Ground")
    # centre of the board: patch (top) is nearer than the ground from above, the ground from below
    assert pick_solid(g.solids, top_view, 0.0, 0.0, eye_z=1.0) == ("metals", patch)
    assert pick_solid(g.solids, top_view, 0.0, 0.0, eye_z=-1.0) == ("metals", ground)
    # the feed wins within a few pixels of it
    port = next(s for s in g.solids if s["kind"] == "port")
    x, y, _ = top_view([port["p1"]])
    assert pick_solid(g.solids, top_view, x[0] + 0.5, y[0], eye_z=1.0) == ("ports", 0)
    # off the board: nothing
    assert pick_solid(g.solids, top_view, 1e4, 1e4, eye_z=1.0) is None
