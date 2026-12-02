"""Automatic rectilinear mesh for solid designs (all lengths in mm).

The mesh is built per axis from *fixed* lines (metal edges, layer interfaces,
ports, the domain edges) and then filled so that

* no cell is larger than the local maximum (lambda / N in the material there),
* neighbouring cells differ by at most ``RATIO``,
* the substrate is resolved with at least ``MIN_SUB_CELLS`` cells in z.

Metal edges get the "thirds rule" (a line 1/3 of a fine cell inside and 2/3
outside the edge), which openEMS recommends for accurate edge currents.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Sequence, Tuple

import numpy as np

from .model import C0, MESH_LEVELS, Solid

RATIO = 1.5
MIN_SUB_CELLS = 4
MAX_LINES_PER_AXIS = 2000


@dataclass
class Mesh:
    x: np.ndarray
    y: np.ndarray
    z: np.ndarray
    domain: Tuple[Tuple[float, float, float], Tuple[float, float, float]]
    res_air: float
    res_sub: float

    @property
    def cells(self) -> int:
        return (len(self.x) - 1) * (len(self.y) - 1) * (len(self.z) - 1)

    def memory_mb(self) -> float:
        # roughly 6 field + 12 operator float32 arrays per cell, plus overhead
        return self.cells * 18 * 4 * 1.3 / 1e6


def wavelength_mm(f_mhz: float, eps: float = 1.0) -> float:
    return C0 / (f_mhz * 1e6) / math.sqrt(eps) * 1e3


def _merge(lines: Sequence[float], tol: float, keep: Sequence[float] = ()) -> List[float]:
    """Drop lines closer than ``tol`` to a kept line; ``keep`` lines are never moved."""
    kept = sorted(set(float(v) for v in keep))
    out: List[float] = list(kept)
    for v in sorted(lines):
        if all(abs(v - k) >= tol for k in kept) and (not out or min(abs(v - o) for o in out) >= tol):
            out.append(v)
    return sorted(out)


def _fill(a: float, b: float, ha: float, hb: float, m: float, ratio: float) -> List[float]:
    """Interior lines for the gap (a, b): cells start near ``ha`` at a and ``hb`` at b and
    grow by ``ratio`` towards the middle, never above ``m``."""
    L = b - a
    if L <= min(m, ha * ratio, hb * ratio) + 1e-12:
        return []
    left, right = [], []
    sl, sr = min(ha * ratio, m), min(hb * ratio, m)
    total = 0.0
    while total < L:
        if sl <= sr:
            left.append(sl)
            total += sl
            sl = min(sl * ratio, m)
        else:
            right.append(sr)
            total += sr
            sr = min(sr * ratio, m)
    sizes = left + right[::-1]
    # with or without the last cell added, whichever needs less stretching
    if len(sizes) > 1:
        alt = left[:-1] + right[::-1] if left and (not right or left[-1] >= right[-1]) else left + right[:0:-1][::-1]
        if alt and abs(L / sum(alt) - 1) < abs(L / sum(sizes) - 1) and max(alt) * L / sum(alt) <= m * 1.05:
            sizes = alt
    scale = L / sum(sizes)
    out, x = [], a
    for d in sizes[:-1]:
        x += d * scale
        out.append(x)
    return out


def smooth(fixed: Sequence[float], max_res, ratio: float = RATIO) -> np.ndarray:
    """Fill between fixed lines; ``max_res(x)`` gives the largest cell allowed at x."""
    pts = sorted(set(float(v) for v in fixed))
    if len(pts) < 2:
        return np.array(pts)
    gaps = np.diff(pts)
    # target cell size at each fixed line: no larger than its neighbouring gaps
    h = []
    for i, v in enumerate(pts):
        cand = [max_res(v)]
        if i > 0:
            cand.append(gaps[i - 1])
        if i < len(gaps):
            cand.append(gaps[i])
        h.append(min(cand))
    lines = [pts[0]]
    for i, (a, b) in enumerate(zip(pts[:-1], pts[1:])):
        m = max_res(0.5 * (a + b))
        lines += _fill(a, b, h[i], h[i + 1], m, ratio)
        lines.append(b)
    return np.array(lines)


def _thirds(lo: float, hi: float, d: float) -> List[float]:
    """Lines for a metal spanning [lo, hi] on one axis (thirds rule, d = fine cell)."""
    if hi - lo < 2 * d:
        return [lo, hi]
    return [lo + d / 3, lo - 2 * d / 3, hi - d / 3, hi + 2 * d / 3]


def build(s: Solid) -> Mesh:
    n = MESH_LEVELS.get(s.mesh, 20)
    f_max = s.f_stop
    f_mid = 0.5 * (s.f_start + s.f_stop)
    res_air = wavelength_mm(f_max) / n
    res_sub = wavelength_mm(f_max, s.eps_max) / n
    # the finest cell: a third of the material cell, and small enough to resolve the
    # narrowest metal and every port gap with a few cells
    feats = []
    for m in s.metals:
        if m.rect:
            feats += [m.rect[2] - m.rect[0], m.rect[3] - m.rect[1]]
    for p in s.ports:
        g = abs(p.b[p.ny] - p.a[p.ny])
        if g > 0 and p.ny != 2:
            feats.append(g)
    fine = min([res_sub / 3.0] + [f / 2.0 for f in feats if f > 0])

    (bx0, by0, bz0), (bx1, by1, bz1) = s.bounds()
    pad = wavelength_mm(f_mid) / 4.0
    dom0 = (bx0 - pad, by0 - pad, bz0 - pad)
    dom1 = (bx1 + pad, by1 + pad, bz1 + pad)

    fx, fy = [dom0[0], dom1[0], s.board[0], s.board[2]], [dom0[1], dom1[1], s.board[1], s.board[3]]
    for m in s.metals:
        if m.rect:
            fx += _thirds(m.rect[0], m.rect[2], fine)
            fy += _thirds(m.rect[1], m.rect[3], fine)
        else:
            xs = [p[0] for p in m.points]
            ys = [p[1] for p in m.points]
            fx += [min(xs), max(xs)]
            fy += [min(ys), max(ys)]
            # long straight edges of an outline (zone fills, imported pads) get a line too
            n = len(m.points)
            for k in range(n):
                (ax, ay), (bx, by) = m.points[k], m.points[(k + 1) % n]
                if abs(ax - bx) < 1e-9 and abs(ay - by) >= 2 * fine:
                    fx.append(ax)
                elif abs(ay - by) < 1e-9 and abs(ax - bx) >= 2 * fine:
                    fy.append(ay)
    for v in s.vias:
        # a line through the centre: the via is written as a box round it (see csx)
        fx.append(v.x)
        fy.append(v.y)
    for b in s.blocks:
        fx += [b.p0[0], b.p1[0]]
        fy += [b.p0[1], b.p1[1]]
    fz_extra = []
    keep_x, keep_y, keep_z = [], [], []
    for p in s.ports:
        for q in (p.a, p.b):
            keep_x.append(q[0])
            keep_y.append(q[1])
            keep_z.append(q[2])
    for m in s.metals:
        fz_extra.append(m.z)
    for b in s.blocks:
        fz_extra += [b.p0[2], b.p1[2]]
    fx = _merge(fx, fine / 2, keep_x)
    fy = _merge(fy, fine / 2, keep_y)

    # the dense region: board, dielectric blocks and metal (wire-like metal needs fine cells too)
    (dx0, dy0, dz0), (dx1, dy1, dz1) = s.bounds()
    in_board_x = lambda x: res_sub if dx0 - res_sub <= x <= dx1 + res_sub else res_air  # noqa: E731
    in_board_y = lambda y: res_sub if dy0 - res_sub <= y <= dy1 + res_sub else res_air  # noqa: E731

    # z: every interface, the substrate split into enough cells
    fz = [dom0[2], dom1[2]] + list(s.levels) + fz_extra
    sub_cell = min([res_sub] + [(l.z1 - l.z0) / MIN_SUB_CELLS for l in s.layers]
                   + [(b.p1[2] - b.p0[2]) / MIN_SUB_CELLS for b in s.blocks])
    zlo, zhi = dz0, dz1
    in_sub_z = lambda z: sub_cell if zlo <= z <= zhi else res_air  # noqa: E731

    x = smooth(fx, in_board_x)
    y = smooth(fy, in_board_y)
    z = smooth(_merge(fz, sub_cell / 4, keep_z + list(s.levels)), in_sub_z)
    return Mesh(x, y, z, (dom0, dom1), res_air, res_sub)


def estimate(s: Solid, mesh: Mesh) -> dict:
    """Cells, memory and a rough time-step count for the pre-run estimate."""
    dmin = min(np.min(np.diff(mesh.x)), np.min(np.diff(mesh.y)), np.min(np.diff(mesh.z))) * 1e-3
    dt = 0.9 * dmin / (C0 * math.sqrt(3))            # Courant limit, s
    bw = (s.f_stop - s.f_start) * 1e6
    # Gaussian pulse plus ringdown: about 20 / bandwidth for a moderate-Q antenna
    t_needed = 20.0 / max(bw, 1.0)
    steps = int(min(s.max_steps, t_needed / dt))
    return {"cells": mesh.cells, "memory_mb": mesh.memory_mb(), "timestep_s": dt, "steps": steps,
            "lines": (len(mesh.x), len(mesh.y), len(mesh.z))}
