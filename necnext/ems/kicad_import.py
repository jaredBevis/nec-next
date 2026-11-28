"""Import the antenna region of a KiCad board as a solid (openEMS) design.

Only the copper inside a *crop rectangle* is read, so a large RF board with a
busy ground net costs no more than the antenna itself.  The crop is applied
while the board is read: every track, pad, via and zone fill is turned into an
outline and clipped to the rectangle, and anything wholly outside is skipped.

What comes across:

* the stackup (dielectric thickness, eps_r and loss tangent from the board's
  stackup; KiCad's defaults when the board has none).  Copper layers with no
  copper inside the crop are dropped and the dielectric either side merged,
  which keeps thin inner prepregs from forcing a tiny FDTD cell;
* tracks and arcs (axis-aligned straight tracks become rectangles, which mesh
  best), pads of every shape, copper graphics, and zone fills (holes kept);
* vias and plated holes as copper cylinders between the levels they join;
* the board outline (Edge.Cuts), cut down to the crop, as the substrate;
* a feed port: either from a pad down to the ground copper under it, or across
  the gap between two pads (for example a 0 ohm or matching footprint).

Coordinates are moved so the crop centre is the origin, with y pointing up
(KiCad's y points down).  ``design["source"]`` records the file, the crop and
the origin so results can be related back to the board.
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from . import kicad_pcb as K
from .model import new_solid

Pt = Tuple[float, float]
Poly = List[Pt]

KICAD_EPS = 4.5        # KiCad's default dielectric constant (FR4)
KICAD_TAN_D = 0.02
CIRCLE_SEGS = 16
MAX_POINTS = 4000      # a polygon with more vertices than this is simplified


class ImportError_(Exception):
    pass


# ------------------------------------------------------------------ geometry helpers
def _circle(c: Pt, r: float, n: int = CIRCLE_SEGS) -> Poly:
    return [(c[0] + r * math.cos(2 * math.pi * k / n), c[1] + r * math.sin(2 * math.pi * k / n))
            for k in range(n)]


def _stadium(p0: Pt, p1: Pt, w: float, n: int = 8) -> Poly:
    (x0, y0), (x1, y1) = p0, p1
    a = math.atan2(y1 - y0, x1 - x0)
    r = w / 2.0
    pts = []
    for k in range(n + 1):
        t = a - math.pi / 2 + math.pi * k / n
        pts.append((x1 + r * math.cos(t), y1 + r * math.sin(t)))
    for k in range(n + 1):
        t = a + math.pi / 2 + math.pi * k / n
        pts.append((x0 + r * math.cos(t), y0 + r * math.sin(t)))
    return pts


def _track(p0: Pt, p1: Pt, w: float) -> Poly:
    """A KiCad track (round ends).  Axis-aligned tracks become rectangles that
    include the end caps, which is how they mesh best."""
    if abs(p0[0] - p1[0]) < 1e-9 or abs(p0[1] - p1[1]) < 1e-9:
        h = w / 2.0
        x0, x1 = sorted((p0[0], p1[0]))
        y0, y1 = sorted((p0[1], p1[1]))
        if abs(p0[0] - p1[0]) < 1e-9:
            x0, x1, y0, y1 = p0[0] - h, p0[0] + h, y0 - h, y1 + h
        else:
            x0, x1, y0, y1 = x0 - h, x1 + h, p0[1] - h, p0[1] + h
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return _stadium(p0, p1, w)


def _arc_track(s: Pt, m: Pt, e: Pt, w: float) -> List[Poly]:
    c = K.circumcenter(s, m, e)
    if c is None:
        return [_stadium(s, e, w)]
    R = math.hypot(s[0] - c[0], s[1] - c[1])
    h = w / 2.0
    pts = K.arc_points(s, m, e, 32)
    if R - h <= 1e-4:
        return [_stadium(pts[i], pts[i + 1], w) for i in range(len(pts) - 1)]

    def rad(p, r):
        a = math.atan2(p[1] - c[1], p[0] - c[0])
        return (c[0] + r * math.cos(a), c[1] + r * math.sin(a))
    outer = [rad(p, R + h) for p in pts]
    inner = [rad(p, R - h) for p in pts[::-1]]
    return [outer + inner, _circle(s, h), _circle(e, h)]


def _keyhole(outer: Poly, holes: Sequence[Poly]) -> Poly:
    """One outline with each hole joined to it by a zero-width slit (KiCad's own
    'fractured' form), which a CSXCAD polygon fills correctly."""
    out = list(outer)
    for h in holes:
        if len(h) < 3:
            continue
        # join the hole's left-most point to the nearest outline vertex
        hi = min(range(len(h)), key=lambda i: h[i][0])
        hp = h[hi]
        oi = min(range(len(out)), key=lambda i: (out[i][0] - hp[0]) ** 2 + (out[i][1] - hp[1]) ** 2)
        ring = h[hi:] + h[:hi]
        if (K.signed_area(ring) > 0) == (K.signed_area(out) > 0):
            ring = [ring[0]] + ring[1:][::-1]
        out = out[:oi + 1] + ring + [ring[0], out[oi]] + out[oi + 1:]
    return out


def _xf(p: Pt, angle: float, center: Pt) -> Pt:
    q = K.rot(p, angle)
    return (q[0] + center[0], q[1] + center[1])


def _pad(shape, center, size, angle, ex) -> List[Poly]:
    w, h = size
    loc: List[Poly]
    if shape == "circle":
        loc = [_circle((0, 0), w / 2.0)]
    elif shape == "oval":
        if abs(w - h) < 1e-9:
            loc = [_circle((0, 0), w / 2.0)]
        elif w > h:
            loc = [_stadium((-(w - h) / 2, 0), ((w - h) / 2, 0), h)]
        else:
            loc = [_stadium((0, -(h - w) / 2), (0, (h - w) / 2), w)]
    elif shape in ("rect", "roundrect", "chamfered_rect"):
        # rounded or chamfered corners are left square: a fraction of a cell
        loc = [[(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]]
    elif shape == "trapezoid":
        dx, dy = ex["delta"][0] / 2.0, ex["delta"][1] / 2.0
        hx, hy = w / 2.0, h / 2.0
        kc = [(-hx - dy, hy + dx), (hx + dy, hy - dx), (hx - dy, -hy + dx), (-hx + dy, -hy - dx)]
        loc = [[K.k2f(p) for p in kc]]
    elif shape == "custom":
        if ex.get("anchor") == "rect":
            loc = [[(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]]
        else:
            loc = [_circle((0, 0), w / 2.0)]
        loc += prims_to_polys(ex.get("prims", []))
    else:
        loc = [_circle((0, 0), w / 2.0)]
    return [[_xf(p, angle, center) for p in poly] for poly in loc]


def prims_to_polys(prims) -> List[Poly]:
    """pcb-fem 2D primitives -> closed outlines (mm, y up)."""
    out: List[Poly] = []
    for p in prims:
        k = p[0]
        if k == "seg":
            if p[3] > 1e-4:
                out.append(_track(p[1], p[2], p[3]))
        elif k == "arc":
            if p[4] > 1e-4:
                out.extend(_arc_track(p[1], p[2], p[3], p[4]))
        elif k == "disk":
            out.append(_circle(p[1], p[2]))
        elif k == "ring":
            outer = _circle(p[1], p[2])
            out.append(_keyhole(outer, [_circle(p[1], p[3])]) if p[3] > 1e-4 else outer)
        elif k == "poly":
            if len(p[1]) >= 3:
                out.append(_keyhole(p[1], p[2]) if p[2] else list(p[1]))
        elif k == "zone":           # KiCad's fractured fill, used as it is
            if len(p[1]) >= 3:
                out.append(list(p[1]))
        elif k == "pad":
            out.extend(_pad(*p[1:]))
    return out


def clip(poly: Poly, r: Tuple[float, float, float, float]) -> Poly:
    """Sutherland-Hodgman clip of a polygon to the rectangle r = (x0, y0, x1, y1)."""
    x0, y0, x1, y1 = r

    def edge(pts, inside, inter):
        res = []
        n = len(pts)
        for i in range(n):
            cur, prev = pts[i], pts[i - 1]
            ci, pi = inside(cur), inside(prev)
            if ci:
                if not pi:
                    res.append(inter(prev, cur))
                res.append(cur)
            elif pi:
                res.append(inter(prev, cur))
        return res

    def ix(a, b, x):
        t = (x - a[0]) / (b[0] - a[0])
        return (x, a[1] + t * (b[1] - a[1]))

    def iy(a, b, y):
        t = (y - a[1]) / (b[1] - a[1])
        return (a[0] + t * (b[0] - a[0]), y)
    pts = list(poly)
    for inside, inter in ((lambda p: p[0] >= x0, lambda a, b: ix(a, b, x0)),
                          (lambda p: p[0] <= x1, lambda a, b: ix(a, b, x1)),
                          (lambda p: p[1] >= y0, lambda a, b: iy(a, b, y0)),
                          (lambda p: p[1] <= y1, lambda a, b: iy(a, b, y1))):
        if not pts:
            break
        pts = edge(pts, inside, inter)
    return pts


def _dedupe(pts: Poly, tol: float = 1e-6) -> Poly:
    out: Poly = []
    for p in pts:
        if not out or abs(p[0] - out[-1][0]) > tol or abs(p[1] - out[-1][1]) > tol:
            out.append(p)
    while len(out) > 1 and abs(out[0][0] - out[-1][0]) <= tol and abs(out[0][1] - out[-1][1]) <= tol:
        out.pop()
    # drop collinear middle points
    changed = True
    while changed and len(out) > 3:
        changed = False
        for i in range(len(out)):
            a, b, c = out[i - 1], out[i], out[(i + 1) % len(out)]
            cross = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
            same_dir = (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1]) > 0
            if abs(cross) < 1e-9 and same_dir:
                del out[i]
                changed = True
                break
    return out


def as_rect(pts: Poly) -> Optional[Tuple[float, float, float, float]]:
    """(x0, y0, x1, y1) if the outline is an axis-aligned rectangle."""
    if len(pts) != 4:
        return None
    xs = sorted(set(round(p[0], 6) for p in pts))
    ys = sorted(set(round(p[1], 6) for p in pts))
    if len(xs) != 2 or len(ys) != 2:
        return None
    for i in range(4):
        a, b = pts[i], pts[(i + 1) % 4]
        if abs(a[0] - b[0]) > 1e-6 and abs(a[1] - b[1]) > 1e-6:
            return None
    return xs[0], ys[0], xs[1], ys[1]


def _bbox(pts) -> Tuple[float, float, float, float]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _overlaps(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# ------------------------------------------------------------------ board reading
class _Board(K.Board):
    """pcb-fem's reader with two changes for openEMS: zone fills keep KiCad's own
    fractured outline (a CSXCAD polygon fills it, holes and all), and copper
    graphics inside footprints (common in antenna footprints) are read too."""

    def _zone(self, c, g):
        filled = K.findall(c, "filled_polygon")
        if not filled:
            g.warnings.append("A zone on %s has no fill data (refill zones in KiCad and save)"
                              % (K.val(c, "layer") or K.val(c, "layers")))
            return
        for fp in filled:
            ly = str(K.val(fp, "layer", K.val(c, "layer", "")))
            if ly not in self.cu:
                continue
            pts = self._pts(K.find(fp, "pts"))
            if len(pts) >= 3:
                g.layers[ly].append(("zone", pts))
                g.routed.add(ly)
                g.counts["zone_islands"] += 1

    def _footprint(self, fp, geo, wanted, npth, pending):
        super()._footprint(fp, geo, wanted, npth, pending)
        fat = K.find(fp, "at")
        fpos = K.k2f((float(fat[1]), float(fat[2])))
        fang = float(fat[3]) if len(fat) > 3 else 0.0
        for c in fp[1:]:
            if not K.is_node(c) or not str(c[0]).startswith("fp_"):
                continue
            if c[0] not in ("fp_line", "fp_arc", "fp_circle", "fp_rect", "fp_poly", "fp_curve"):
                continue
            ly = str(K.val(c, "layer", ""))
            if ly not in self.cu:
                continue
            net = self.item_net(c)
            if net not in wanted:
                continue
            prims = self._graphic(c, fpos, fang)
            geo[net].layers[ly].extend(prims)
            geo[net].routed.add(ly)
            geo[net].counts["graphics"] += len(prims)

    def outline(self) -> Optional[Tuple[float, float, float, float]]:
        """Bounding box of Edge.Cuts in KiCad coordinates (y down)."""
        pts: List[Pt] = []

        def take(c, origin=(0.0, 0.0), angle=0.0):
            if str(K.val(c, "layer", "")) != "Edge.Cuts":
                return
            for key in ("start", "end", "mid", "center"):
                p = K.xy(c, key)
                if p is not None:
                    q = K.add(K.rot(K.k2f(p), angle), origin)
                    pts.append((q[0], -q[1]))
            if c[0] in ("gr_circle", "fp_circle"):
                ctr, e = K.xy(c, "center"), K.xy(c, "end")
                if ctr and e:
                    r = math.hypot(e[0] - ctr[0], e[1] - ctr[1])
                    q = K.add(K.rot(K.k2f(ctr), angle), origin)
                    pts.extend([(q[0] - r, -q[1] - r), (q[0] + r, -q[1] + r)])
            for p in K.findall(K.find(c, "pts") or ["pts"], "xy"):
                q = K.add(K.rot(K.k2f((float(p[1]), float(p[2]))), angle), origin)
                pts.append((q[0], -q[1]))
        for c in self.root[1:]:
            if not K.is_node(c):
                continue
            if c[0].startswith("gr_"):
                take(c)
            elif c[0] in ("footprint", "module"):
                fat = K.find(c, "at")
                fpos = K.k2f((float(fat[1]), float(fat[2])))
                fang = float(fat[3]) if len(fat) > 3 else 0.0
                for g in c[1:]:
                    if K.is_node(g) and str(g[0]).startswith("fp_"):
                        take(g, fpos, fang)
        return _bbox(pts) if pts else None


@dataclass
class Dielectric:
    name: str
    thickness: float
    eps_r: float
    tan_d: float


def read_stackup(board: _Board) -> Tuple[List[str], List[Dielectric]]:
    """Copper layers top to bottom and the dielectrics between them (top to bottom),
    with eps_r and loss tangent (weighted over sub-layers)."""
    setup = K.find(board.root, "setup")
    st = K.find(setup, "stackup") if setup else None
    cu = list(board.cu)
    diel: List[Dielectric] = []
    if st:
        seq = []
        for ln in K.findall(st, "layer"):
            name = str(ln[1])
            typ = str(K.val(ln, "type", "")).lower()
            if name.endswith(".Cu") or typ == "copper":
                seq.append(("cu", name))
            elif any(k in typ for k in ("core", "prepreg", "dielectric")) or name.startswith("dielectric"):
                subs = [[0.0, None, None]]
                for item in ln[2:]:
                    if item == "addsublayer":
                        subs.append([0.0, None, None])
                    elif K.is_node(item) and len(item) > 1:
                        try:
                            v = float(item[1])
                        except ValueError:
                            continue
                        if item[0] == "thickness":
                            subs[-1][0] = v
                        elif item[0] == "epsilon_r":
                            subs[-1][1] = v
                        elif item[0] == "loss_tangent":
                            subs[-1][2] = v
                t = sum(s[0] for s in subs)
                if t <= 0:
                    continue
                er = t / sum(s[0] / (s[1] or KICAD_EPS) for s in subs if s[0] > 0)
                td = sum(s[0] * (s[2] if s[2] is not None else KICAD_TAN_D) for s in subs) / t
                seq.append(("di", Dielectric(name, t, er, td)))
        if [s[1] for s in seq if s[0] == "cu"] == cu:
            # dielectrics between the first and the last copper only (masks are left out)
            started = False
            for kind, v in seq:
                if kind == "cu":
                    started = True
                elif started and kind == "di":
                    diel.append(v)
            # drop a trailing dielectric below the last copper, if any
            n_after = 0
            for kind, v in reversed(seq):
                if kind == "cu":
                    break
                if kind == "di":
                    n_after += 1
            if n_after:
                diel = diel[:-n_after]
            if len(diel) == len(cu) - 1:
                return cu, diel
    # no usable stackup: KiCad's own default, the board thickness split evenly
    total = K.fval(K.find(board.root, "general") or ["general"], "thickness", 1.6)
    n = max(len(cu) - 1, 1)
    t = max(total - len(cu) * 0.035, 0.1) / n
    return cu, [Dielectric(f"dielectric {i + 1}", t, KICAD_EPS, KICAD_TAN_D) for i in range(len(cu) - 1)]


# ------------------------------------------------------------------ import
@dataclass
class PortSpec:
    """``kind`` "pad": from pad ``a`` down to the ground copper under it.
    ``kind`` "gap": across the gap between pads ``a`` and ``b``."""
    kind: str
    a: str
    b: str = ""
    R: float = 50.0
    ground_net: str = ""        # "" = the net called GND (or the first one matching *GND*)


@dataclass
class ImportOptions:
    crop: Optional[Tuple[float, float, float, float]] = None   # KiCad x0, y0, x1, y1 (mm, y down)
    nets: Sequence[str] = ("*",)        # patterns; "" (copper with no net) is always included
    ports: Sequence[PortSpec] = ()
    f_start: float = 2000.0
    f_stop: float = 3000.0
    drop_empty_layers: bool = True
    mesh: str = "coarse"


@dataclass
class ImportReport:
    design: dict
    counts: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)


@dataclass
class BoardInfo:
    path: str
    copper: List[str]
    dielectrics: List[Dielectric]
    nets: List[str]
    outline: Optional[Tuple[float, float, float, float]]
    pads: List[Tuple[str, str, Pt]]          # (label, net, KiCad x, y)
    sketch: List[Tuple[bool, str, list]] = field(default_factory=list)
    # (on top layer, "line" | "poly", points in KiCad x, y) for a quick picture of the copper


def board_info(path: str) -> BoardInfo:
    """Layers, nets, outline and pads, for the import dialog."""
    b = _Board(path)
    cu, diel = read_stackup(b)
    nets = b.net_names()
    geo = b.extract(nets + [""])
    pads = []
    for net, g in geo.items():
        for t in g.terminals:
            if t.kind == "pad":
                pads.append((t.label, net, (t.center[0], -t.center[1])))
    pads.sort(key=lambda p: _natural(p[0]))
    sketch = []
    outer = {cu[0]: True, cu[-1]: False}
    for g in geo.values():
        for ly, prims in g.layers.items():
            if ly not in outer:
                continue
            for pr in prims:
                if pr[0] == "seg":
                    sketch.append((outer[ly], "line", [(pr[1][0], -pr[1][1]), (pr[2][0], -pr[2][1]), pr[3]]))
                elif pr[0] == "arc":
                    pts = K.arc_points(pr[1], pr[2], pr[3], 16)
                    for a, c in zip(pts, pts[1:]):
                        sketch.append((outer[ly], "line", [(a[0], -a[1]), (c[0], -c[1]), pr[4]]))
                elif pr[0] in ("zone", "poly") and len(pr[1]) >= 3:
                    pts = pr[1][::max(1, len(pr[1]) // 400)]
                    sketch.append((outer[ly], "poly", [(x, -y) for x, y in pts]))
    return BoardInfo(path, cu, diel, nets, b.outline(), pads, sketch)


def _natural(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def import_board(path: str, opts: ImportOptions) -> ImportReport:
    b = _Board(path)
    warnings: List[str] = list(b.warnings)
    cu, diel = read_stackup(b)
    nets = b.select_nets(list(opts.nets)) if opts.nets else b.net_names()
    geo = b.extract(sorted(set(nets) | {""}))
    outline = b.outline()

    # crop rectangle in the y-up frame used by the reader
    if opts.crop:
        kx0, ky0, kx1, ky1 = opts.crop
        kx0, kx1 = sorted((kx0, kx1))
        ky0, ky1 = sorted((ky0, ky1))
    elif outline:
        kx0, ky0, kx1, ky1 = outline
    else:
        raise ImportError_("The board has no Edge.Cuts outline, so give a crop region.")
    crop = (kx0, -ky1, kx1, -ky0)
    ox, oy = (crop[0] + crop[2]) / 2, (crop[1] + crop[3]) / 2

    # via annular rings: the via itself is a copper cylinder, so a ring only matters
    # where no other copper covers it (and it never keeps a layer in the model)
    via_xy = {(round(h.center[0], 4), round(h.center[1], 4))
              for g in geo.values() for h in g.holes if h.kind in ("via", "blind", "buried", "micro")}
    ring_prims: Dict[str, List[Tuple[str, tuple]]] = {ly: [] for ly in cu}

    # copper inside the crop, per layer
    per_layer: Dict[str, List[Tuple[str, Poly]]] = {ly: [] for ly in cu}
    counts: Dict[str, int] = {"tracks": 0, "pads": 0, "zones": 0, "graphics": 0, "vias": 0, "clipped": 0}
    for net, g in geo.items():
        for ly, prims in g.layers.items():
            for prim in prims:
                if prim[0] == "disk" and (round(prim[1][0], 4), round(prim[1][1], 4)) in via_xy:
                    ring_prims[ly].append((net, prim))
                    continue
                kind = {"seg": "tracks", "arc": "tracks", "pad": "pads", "zone": "zones"}.get(prim[0], "graphics")
                for poly in prims_to_polys([prim]):
                    if len(poly) < 3 or not _overlaps(_bbox(poly), crop):
                        continue
                    bb = _bbox(poly)
                    inside = bb[0] >= crop[0] and bb[1] >= crop[1] and bb[2] <= crop[2] and bb[3] <= crop[3]
                    pts = poly if inside else clip(poly, crop)
                    pts = _dedupe(pts)
                    if len(pts) < 3 or abs(K.signed_area(pts)) < 1e-6:
                        continue
                    if not inside:
                        counts["clipped"] += 1
                    per_layer[ly].append((net, pts))
                    counts[kind] += 1
        warnings += g.warnings

    holes = []
    seen_holes = set()
    for net, g in geo.items():
        for h in g.holes:
            if not h.plated:
                continue
            c = h.center
            key = (round(c[0], 4), round(c[1], 4))
            if key in seen_holes or not (crop[0] <= c[0] <= crop[2] and crop[1] <= c[1] <= crop[3]):
                continue
            seen_holes.add(key)
            holes.append((net, h))
    npth = [h for h in getattr(b, "npth", []) if crop[0] <= h.center[0] <= crop[2] and crop[1] <= h.center[1] <= crop[3]]
    if npth:
        warnings.append(f"{len(npth)} unplated hole(s) in the crop were left out (copper is not cut there).")

    # pads usable for ports
    pads: Dict[str, Tuple[str, object]] = {}
    for net, g in geo.items():
        for t in g.terminals:
            if t.kind == "pad":
                pads.setdefault(t.label, (net, t))

    # which copper levels to keep
    used = {ly for ly, items in per_layer.items() if items}
    for ps in opts.ports:
        for lbl in (ps.a, ps.b):
            if lbl and lbl in pads:
                t = pads[lbl][1]
                used.add(t.layers[t.default_side])
    keep = [ly for ly in cu if ly in used or not opts.drop_empty_layers]
    if not keep:
        raise ImportError_("There is no copper inside the crop region.")
    # copper wholly inside a rectangle on the same layer adds nothing (openEMS would
    # only report it as unused); drop it
    for ly in keep:
        rects = [as_rect(pts) for _, pts in per_layer[ly]]
        big = [r for r in rects if r]
        kept_items = []
        for (net, pts), r in zip(per_layer[ly], rects):
            bb = _bbox(pts)
            if any(o != r and o[0] <= bb[0] + 1e-9 and o[1] <= bb[1] + 1e-9 and o[2] >= bb[2] - 1e-9
                   and o[3] >= bb[3] - 1e-9 for o in big):
                counts["covered"] = counts.get("covered", 0) + 1
                continue
            kept_items.append((net, pts))
        per_layer[ly] = kept_items
    for ly in keep:
        for net, prim in ring_prims[ly]:
            c = prim[1]
            if not (crop[0] <= c[0] <= crop[2] and crop[1] <= c[1] <= crop[3]):
                continue
            if any(K.point_in_poly(c, pts) for _, pts in per_layer[ly]):
                continue
            per_layer[ly].append((net, _circle(c, prim[2])))

    # z of each copper layer, from the bottom (B.Cu) up; KiCad lists top first
    zcu: Dict[str, float] = {}
    z = 0.0
    for i in range(len(cu) - 1, -1, -1):
        zcu[cu[i]] = z
        if i > 0:
            z += diel[i - 1].thickness
    total = z
    # interfaces kept: board bottom and top plus every kept copper
    zs = sorted(set([0.0, total] + [zcu[ly] for ly in keep]))
    layers = []
    bottom_up = list(reversed(diel))      # dielectric k sits between zcu[cu[-1-k]] and the next
    edges = []
    zz = 0.0
    for d in bottom_up:
        edges.append((zz, zz + d.thickness, d))
        zz += d.thickness
    for k in range(len(zs) - 1):
        za, zb = zs[k], zs[k + 1]
        parts = [(min(e1, zb) - max(e0, za), d) for e0, e1, d in edges if min(e1, zb) - max(e0, za) > 1e-9]
        t = sum(p for p, _ in parts)
        er = t / sum(p / d.eps_r for p, d in parts)
        td = sum(p * d.tan_d for p, d in parts) / t
        nm = parts[0][1].name if len(parts) == 1 else f"{parts[-1][1].name} to {parts[0][1].name}"
        layers.append({"name": nm, "thickness": f"{t:.4g}", "eps_r": f"{er:.4g}", "tan_d": f"{td:.4g}"})
    level_of = {ly: zs.index(zcu[ly]) for ly in keep}
    if opts.drop_empty_layers and len(keep) < len(cu):
        dropped = [ly for ly in cu if ly not in keep]
        warnings.append("Copper layers with nothing in the crop were left out and the dielectric merged: "
                        + ", ".join(dropped) + ".")

    def loc(p: Pt) -> Tuple[float, float]:
        return (p[0] - ox, p[1] - oy)

    def num(v: float) -> str:
        return f"{v:.4f}".rstrip("0").rstrip(".") if abs(v) > 5e-5 else "0"

    name = os.path.splitext(os.path.basename(path))[0]
    d = new_solid(f"{name} (KiCad import)")
    d["variables"] = {}

    # substrate: the outline cut down to the crop
    if outline:
        ox0, oy0, ox1, oy1 = outline[0], -outline[3], outline[2], -outline[1]
        sb = (max(ox0, crop[0]), max(oy0, crop[1]), min(ox1, crop[2]), min(oy1, crop[3]))
        if sb[2] <= sb[0] or sb[3] <= sb[1]:
            sb = crop
            warnings.append("The crop region is outside the board outline; the substrate fills the crop.")
    else:
        sb = crop
    cx, cy = loc(((sb[0] + sb[2]) / 2, (sb[1] + sb[3]) / 2))
    d["board"] = {"width": num(sb[2] - sb[0]), "length": num(sb[3] - sb[1]), "x": num(cx), "y": num(cy)}
    d["layers"] = layers

    metals = []
    for ly in keep:
        for i, (net, pts) in enumerate(per_layer[ly]):
            lp = [loc(p) for p in pts]
            nm = f"{ly} {net or 'no net'} {i + 1}"
            r = as_rect(lp)
            if r:
                metals.append({"name": nm, "level": level_of[ly], "shape": "rect", "net": net,
                               "x": num((r[0] + r[2]) / 2), "y": num((r[1] + r[3]) / 2),
                               "w": num(r[2] - r[0]), "l": num(r[3] - r[1])})
            else:
                if len(lp) > MAX_POINTS:
                    step = int(math.ceil(len(lp) / MAX_POINTS))
                    lp = lp[::step]
                    warnings.append(f"{nm}: outline simplified to {len(lp)} points.")
                metals.append({"name": nm, "level": level_of[ly], "shape": "polygon", "net": net,
                               "points": [[num(x), num(y)] for x, y in lp]})
    d["metals"] = metals

    vias = []
    for net, h in holes:
        # the barrel between the kept levels inside the hole's span
        span = [ly for ly in cu[cu.index(h.top):cu.index(h.bot) + 1] if ly in level_of]
        if len(span) < 2:
            continue
        x, y = loc(h.center)
        vias.append({"x": num(x), "y": num(y), "from": level_of[span[-1]], "to": level_of[span[0]],
                     "diameter": num(max(h.size)), "net": net})
    counts["vias"] = len(vias)
    d["vias"] = vias

    # ports
    gnd_nets = [n for n in b.net_names() if n.upper() in ("GND", "/GND")] or \
               [n for n in b.net_names() if "GND" in n.upper()]
    ports = []
    for pi, ps in enumerate(opts.ports):
        if ps.a not in pads:
            raise ImportError_(f"Pad {ps.a} was not found on the board.")
        net_a, ta = pads[ps.a]
        lya = ta.layers[ta.default_side]
        if ps.kind == "gap":
            if ps.b not in pads:
                raise ImportError_(f"Pad {ps.b} was not found on the board.")
            net_b, tb = pads[ps.b]
            lyb = tb.layers[tb.default_side]
            if lyb != lya:
                raise ImportError_(f"Pads {ps.a} and {ps.b} are on different layers.")
            pa, pb = ta.center, tb.center
            dx, dy = pb[0] - pa[0], pb[1] - pa[1]
            axis = 0 if abs(dx) >= abs(dy) else 1
            if min(abs(dx), abs(dy)) > 0.05 * max(abs(dx), abs(dy)):
                warnings.append(f"Port {pi + 1}: pads {ps.a} and {ps.b} are not in line; "
                                "the port runs along the main direction between them.")
            sa = ta.sides[ta.default_side]
            sbp = tb.sides[tb.default_side]
            ha = _half_extent(sa, axis)
            hb = _half_extent(sbp, axis)
            lo, hi = sorted((pa[axis], pb[axis]))
            # gap between the facing pad edges
            if pa[axis] < pb[axis]:
                e0, e1 = pa[axis] + ha, pb[axis] - hb
            else:
                e0, e1 = pb[axis] + hb, pa[axis] - ha
            if e1 - e0 <= 1e-3:
                raise ImportError_(f"Pads {ps.a} and {ps.b} touch, so there is no gap for a port.")
            mid = [(pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2]
            mid[axis] = (e0 + e1) / 2
            x, y = loc((mid[0], mid[1]))
            ports.append({"name": f"{ps.a}–{ps.b}", "dir": "xy"[axis], "x": num(x), "y": num(y),
                          "level": level_of[lya], "gap": num(e1 - e0), "R": num(ps.R)})
        else:
            gnet = ps.ground_net or (gnd_nets[0] if gnd_nets else "")
            za = level_of[lya]
            # the nearest kept level on the far side of the pad with ground copper under its centre
            cands = sorted(level_of.items(), key=lambda kv: abs(kv[1] - za))
            target = None
            for ly, lv in cands:
                if lv == za:
                    continue
                for net, pts in per_layer[ly]:
                    if (not gnet or net == gnet) and K.point_in_poly(ta.center, pts):
                        target = lv
                        break
                if target is not None:
                    break
            if target is None:
                target = 0 if za != 0 else len(zs) - 1
                warnings.append(f"Port {pi + 1}: no {gnet or 'ground'} copper found under pad {ps.a}; "
                                f"the port goes to the {'bottom' if target == 0 else 'top'} of the board.")
            x, y = loc(ta.center)
            ports.append({"name": ps.a, "dir": "z", "x": num(x), "y": num(y),
                          "from": min(za, target), "to": max(za, target), "R": num(ps.R)})
    d["ports"] = ports
    d["sim"] = {"f_start": num(opts.f_start), "f_stop": num(opts.f_stop), "mesh": opts.mesh,
                "boundary": "MUR", "end_db": "-40", "max_steps": "60000"}
    d["source"] = {"kicad": os.path.abspath(path), "crop": [kx0, ky0, kx1, ky1],
                   "origin": [ox, -oy], "levels": {ly: level_of[ly] for ly in keep}}
    d["notes"] = (f"Imported from {os.path.basename(path)}, crop x {kx0:g}–{kx1:g}, y {ky0:g}–{ky1:g} mm "
                  f"(KiCad coordinates). The origin here is KiCad ({ox:g}, {-oy:g}), with y up.")
    if not ports:
        warnings.append("No feed port was chosen. Add one on the Ports tab before running.")
    return ImportReport(d, counts, warnings)


def _half_extent(prim, axis: int) -> float:
    """Half the size of a pad primitive along x (0) or y (1), in the board frame."""
    polys = prims_to_polys([prim])
    if not polys:
        return 0.0
    bb = _bbox([p for poly in polys for p in poly])
    c = prim[2] if prim[0] == "pad" else prim[1]
    return (bb[2] - c[0]) if axis == 0 else (bb[3] - c[1])
