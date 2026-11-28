"""Solid (planar / dielectric) designs for the openEMS engine.

A solid design is a JSON document (saved as .nnx with ``"kind": "solid"``)::

    {
      "kind": "solid", "name": "Patch 2.4 GHz",
      "variables": {"W": "38", "L": "29.5", "h": "1.6"},
      "board":  {"width": "60", "length": "60"},           # substrate size, centred on 0,0
      "layers": [{"name": "FR-4", "thickness": "h", "eps_r": "4.3", "tan_d": "0.02"}],
      "metals": [{"name": "Ground", "level": 0, "shape": "rect", "x": "0", "y": "0",
                  "w": "60", "l": "60"},
                 {"name": "Patch", "level": 1, "shape": "rect", "x": "0", "y": "0", "w": "W", "l": "L"},
                 {"name": "Trace", "level": 1, "shape": "polygon", "points": [["0","0"], ["1","0"], ...]},
                 {"name": "Feed line", "level": 1, "shape": "track", "points": [["0","0"],["0","10"]],
                  "width": "3"}],
      "vias":   [{"x": "0", "y": "5", "from": 0, "to": 1, "diameter": "0.6"}],
      "ports":  [{"name": "Feed", "x": "-6", "y": "0", "from": 0, "to": 1, "R": "50",
                  "amplitude": "1", "phase": "0"}],
      "sim":    {"f_start": "1500", "f_stop": "3500", "mesh": "normal",
                 "boundary": "MUR", "end_db": "-40", "max_steps": "60000"}
    }

Lengths are millimetres; a unit suffix (``1.6mm``, ``0.5in``, ``2cm``) converts.
Frequencies are MHz.  Copper *levels* are the interfaces of the layer stack:
level 0 is the bottom of the first layer (z = 0), level k is the top of layer
k-1.  Metals are zero-thickness sheets (perfect conductor, or copper when
``"conductivity"`` is given).  Every value may be an expression using the
design's variables.
"""
from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from ..deck import DeckError, _UNIT_ALT, _UNITS, evaluate

C0 = 299792458.0  # m/s

# substrate presets: eps_r, loss tangent
SUBSTRATES = {
    "FR-4": (4.3, 0.02),
    "Rogers RO4003C": (3.38, 0.0027),
    "Rogers RO4350B": (3.48, 0.0037),
    "Rogers RT/duroid 5880": (2.2, 0.0009),
    "PTFE": (2.1, 0.0002),
    "Alumina (96%)": (9.4, 0.0004),
    "Air / foam": (1.0, 0.0),
}

SIM_DEFAULTS = {"f_start": "1000", "f_stop": "3000", "mesh": "normal", "boundary": "MUR",
                "end_db": "-40", "max_steps": "60000"}
MESH_LEVELS = {"coarse": 15, "normal": 20, "fine": 30}   # cells per wavelength


class ModelError(Exception):
    pass


def new_solid(name: str = "New solid design") -> dict:
    return {"kind": "solid", "name": name, "variables": {},
            "board": {"width": "60", "length": "60"},
            "layers": [{"name": "FR-4", "thickness": "1.6", "eps_r": "4.3", "tan_d": "0.02"}],
            "metals": [], "vias": [], "ports": [], "sim": dict(SIM_DEFAULTS)}


def is_solid(design: Optional[dict]) -> bool:
    return isinstance(design, dict) and design.get("kind") == "solid"


_LEN_RE = re.compile(r"(\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+)(" + _UNIT_ALT + r")(?![A-Za-z_0-9])")


def _mm_expr(expr: str) -> str:
    """Rewrite unit suffixes so that the expression evaluates in millimetres."""
    def sub(m):
        f = _UNITS[m.group(2)]
        if m.group(2) in ("mm", "cm", "km", "in", "ft"):
            f = f / 1e-3
        return f"({m.group(1)}*{f!r})"
    return _LEN_RE.sub(sub, str(expr))


# --------------------------------------------------------------- evaluated model
@dataclass
class Layer:
    name: str
    z0: float          # mm
    z1: float
    eps_r: float
    tan_d: float


@dataclass
class Metal:
    name: str
    z: float
    points: List[Tuple[float, float]]   # closed outline, mm
    rect: Optional[Tuple[float, float, float, float]] = None   # x0, y0, x1, y1 when rectangular
    conductivity: Optional[float] = None


@dataclass
class Via:
    x: float
    y: float
    z0: float
    z1: float
    radius: float


@dataclass
class Port:
    name: str
    x: float
    y: float
    z0: float
    z1: float
    R: float
    amplitude: float = 1.0
    phase: float = 0.0      # degrees


@dataclass
class Solid:
    """A solid design with every expression evaluated (lengths in mm)."""
    name: str
    board: Tuple[float, float, float, float]      # x0, y0, x1, y1
    layers: List[Layer]
    metals: List[Metal]
    vias: List[Via]
    ports: List[Port]
    f_start: float      # MHz
    f_stop: float
    mesh: str = "normal"
    boundary: str = "MUR"
    end_db: float = -40.0
    max_steps: int = 60000
    symbols: Dict[str, float] = field(default_factory=dict)

    engine_name = "openEMS"

    @property
    def levels(self) -> List[float]:
        zs = [0.0] + [l.z1 for l in self.layers]
        return zs

    @property
    def eps_max(self) -> float:
        return max([1.0] + [l.eps_r for l in self.layers])

    def bounds(self):
        xs = [self.board[0], self.board[2]]
        ys = [self.board[1], self.board[3]]
        for m in self.metals:
            xs += [p[0] for p in m.points]
            ys += [p[1] for p in m.points]
        zs = self.levels
        return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def _symbols(design: dict) -> Dict[str, float]:
    raw = dict(design.get("variables") or {})
    syms: Dict[str, float] = {}
    pending = dict(raw)
    for _ in range(len(pending) + 1):
        progressed = False
        for k, v in list(pending.items()):
            try:
                syms[k] = evaluate(_mm_expr(v), syms)
                del pending[k]
                progressed = True
            except DeckError:
                pass
        if not pending or not progressed:
            break
    if pending:
        k = next(iter(pending))
        raise ModelError(f"Variable '{k}' = '{pending[k]}' cannot be evaluated")
    return syms


def _stadium(p0, p1, w, nseg=8) -> List[Tuple[float, float]]:
    """Outline of a track from p0 to p1 with width w and round ends."""
    (x0, y0), (x1, y1) = p0, p1
    a = math.atan2(y1 - y0, x1 - x0)
    r = w / 2.0
    pts = []
    for k in range(nseg + 1):        # end cap at p1
        t = a - math.pi / 2 + math.pi * k / nseg
        pts.append((x1 + r * math.cos(t), y1 + r * math.sin(t)))
    for k in range(nseg + 1):        # end cap at p0
        t = a + math.pi / 2 + math.pi * k / nseg
        pts.append((x0 + r * math.cos(t), y0 + r * math.sin(t)))
    return pts


def evaluate_design(design: dict) -> Solid:
    if not is_solid(design):
        raise ModelError("Not a solid design")
    syms = _symbols(design)

    def E(v, where, default=None):
        if v is None or (isinstance(v, str) and not v.strip()):
            if default is None:
                raise ModelError(f"{where}: value missing")
            return float(default)
        try:
            return evaluate(_mm_expr(v), syms)
        except DeckError as e:
            raise ModelError(f"{where}: {e}") from None

    b = design.get("board") or {}
    bw, bl = E(b.get("width"), "Board width"), E(b.get("length"), "Board length")
    bx, by = E(b.get("x"), "Board x", 0), E(b.get("y"), "Board y", 0)
    if bw <= 0 or bl <= 0:
        raise ModelError("Board width and length must be positive")
    board = (bx - bw / 2, by - bl / 2, bx + bw / 2, by + bl / 2)

    layers, z = [], 0.0
    for i, l in enumerate(design.get("layers") or []):
        nm = l.get("name") or f"Layer {i + 1}"
        t = E(l.get("thickness"), f"{nm} thickness")
        if t <= 0:
            raise ModelError(f"{nm}: thickness must be positive")
        er = E(l.get("eps_r"), f"{nm} eps_r", 1.0)
        if er < 1:
            raise ModelError(f"{nm}: eps_r must be at least 1")
        layers.append(Layer(nm, z, z + t, er, E(l.get("tan_d"), f"{nm} loss tangent", 0.0)))
        z += t
    levels = [0.0] + [l.z1 for l in layers]

    def level(v, where):
        try:
            k = int(v)
        except (TypeError, ValueError):
            raise ModelError(f"{where}: copper level must be a whole number") from None
        if not 0 <= k < len(levels):
            raise ModelError(f"{where}: copper level {k} does not exist (0 to {len(levels) - 1})")
        return levels[k]

    metals = []
    for i, m in enumerate(design.get("metals") or []):
        nm = m.get("name") or f"Metal {i + 1}"
        zz = level(m.get("level", len(levels) - 1), nm)
        shape = m.get("shape", "rect")
        cond = m.get("conductivity")
        cond = E(cond, f"{nm} conductivity") if cond not in (None, "") else None
        if shape == "rect":
            cx, cy = E(m.get("x"), f"{nm} x", 0), E(m.get("y"), f"{nm} y", 0)
            w, ln = E(m.get("w"), f"{nm} width"), E(m.get("l"), f"{nm} length")
            if w <= 0 or ln <= 0:
                raise ModelError(f"{nm}: width and length must be positive")
            r = (cx - w / 2, cy - ln / 2, cx + w / 2, cy + ln / 2)
            pts = [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]
            metals.append(Metal(nm, zz, pts, r, cond))
        elif shape == "polygon":
            pts = [(E(p[0], f"{nm} point x"), E(p[1], f"{nm} point y")) for p in m.get("points") or []]
            if len(pts) < 3:
                raise ModelError(f"{nm}: a polygon needs at least 3 points")
            metals.append(Metal(nm, zz, pts, None, cond))
        elif shape == "track":
            pts = [(E(p[0], f"{nm} point x"), E(p[1], f"{nm} point y")) for p in m.get("points") or []]
            w = E(m.get("width"), f"{nm} width")
            if len(pts) < 2 or w <= 0:
                raise ModelError(f"{nm}: a track needs two points and a positive width")
            for k in range(len(pts) - 1):
                p0, p1 = pts[k], pts[k + 1]
                if p0[0] == p1[0] or p0[1] == p1[1]:
                    # axis-aligned straight run: a rectangle meshes far better than a stadium
                    x0, x1 = sorted((p0[0], p1[0]))
                    y0, y1 = sorted((p0[1], p1[1]))
                    if p0[0] == p1[0]:
                        x0, x1 = p0[0] - w / 2, p0[0] + w / 2
                    else:
                        y0, y1 = p0[1] - w / 2, p0[1] + w / 2
                    r = (x0, y0, x1, y1)
                    metals.append(Metal(f"{nm} {k + 1}", zz, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], r, cond))
                else:
                    metals.append(Metal(f"{nm} {k + 1}", zz, _stadium(p0, p1, w), None, cond))
        else:
            raise ModelError(f"{nm}: unknown shape '{shape}'")

    vias = []
    for i, v in enumerate(design.get("vias") or []):
        where = f"Via {i + 1}"
        za, zb = sorted((level(v.get("from", 0), where), level(v.get("to", len(levels) - 1), where)))
        vias.append(Via(E(v.get("x"), where + " x"), E(v.get("y"), where + " y"), za, zb,
                        E(v.get("diameter"), where + " diameter", 0.6) / 2))

    ports = []
    for i, p in enumerate(design.get("ports") or []):
        nm = p.get("name") or f"Port {i + 1}"
        za, zb = level(p.get("from", 0), nm), level(p.get("to", len(levels) - 1), nm)
        if za == zb:
            raise ModelError(f"{nm}: a port must join two different copper levels")
        R = E(p.get("R"), f"{nm} R", 50)
        if R <= 0:
            raise ModelError(f"{nm}: port resistance must be positive")
        ports.append(Port(nm, E(p.get("x"), f"{nm} x"), E(p.get("y"), f"{nm} y"), za, zb, R,
                          E(p.get("amplitude"), f"{nm} amplitude", 1.0), E(p.get("phase"), f"{nm} phase", 0.0)))
    if not ports:
        raise ModelError("The design has no port, so there is nothing to feed.")

    s = dict(SIM_DEFAULTS)
    s.update(design.get("sim") or {})
    f0, f1 = E(s["f_start"], "Start frequency"), E(s["f_stop"], "Stop frequency")
    if not 0 < f0 < f1:
        raise ModelError("Stop frequency must be above the start frequency")
    mesh = s.get("mesh", "normal")
    if mesh not in MESH_LEVELS:
        raise ModelError(f"Unknown mesh quality '{mesh}'")
    bc = str(s.get("boundary", "MUR")).upper()
    if bc not in ("MUR", "PML"):
        raise ModelError("Boundary must be MUR or PML")
    return Solid(design.get("name", "Solid design"), board, layers, metals, vias, ports, f0, f1,
                 mesh, bc, E(s.get("end_db"), "End criterion", -40), int(E(s.get("max_steps"), "Max steps", 60000)),
                 syms)


def save(design: dict, path: str) -> None:
    with open(path, "w") as f:
        json.dump(design, f, indent=1)


def copy_design(design: dict) -> dict:
    return copy.deepcopy(design)
