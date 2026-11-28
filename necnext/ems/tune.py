"""Parameter sweeps and resonance tuning for solid designs.

Each step changes one design variable and runs a full openEMS sweep, so a
coarse mesh is the sensible choice while tuning.  ``tune`` moves a length-like
parameter until the S11 minimum sits on a target frequency (secant method,
starting from the assumption that resonance scales as 1 / length).
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence

import numpy as np

from ..engines.base import Engine, EngineError, SweepRequest
from .model import ModelError, evaluate_design


@dataclass
class TuneRow:
    value: float
    f_res: float            # MHz, S11 minimum
    s11_db: float
    bw_mhz: float           # SWR <= 2 bandwidth around the minimum (0 when never below 2)
    z: complex


def resonance(freqs, z0: float = 50.0):
    """(f at the S11 minimum, S11 there in dB, SWR<=2 bandwidth, Z there)."""
    f = np.array([r.freq for r in freqs])
    z = np.array([r.z for r in freqs])
    g = np.abs((z - z0) / (z + z0))
    k = int(np.nanargmin(g))
    fk = f[k]
    if 0 < k < len(f) - 1:          # parabola through the three points round the minimum
        y0, y1, y2 = g[k - 1], g[k], g[k + 1]
        den = y0 - 2 * y1 + y2
        if den > 0:
            fk = f[k] + 0.5 * (y0 - y2) / den * (f[k + 1] - f[k])
    lo = hi = k
    if g[k] <= 1 / 3:
        while lo > 0 and g[lo - 1] <= 1 / 3:
            lo -= 1
        while hi < len(f) - 1 and g[hi + 1] <= 1 / 3:
            hi += 1
        bw = float(f[hi] - f[lo])
    else:
        bw = 0.0
    return float(fk), float(20 * np.log10(max(g[k], 1e-6))), bw, complex(z[k])


def with_value(design: dict, var: str, value: float) -> dict:
    d = copy.deepcopy(design)
    d.setdefault("variables", {})[var] = f"{value:.6g}"
    return d


def current_value(design: dict, var: str) -> float:
    try:
        return float(evaluate_design(design).symbols[var])
    except (KeyError, ModelError) as e:
        raise ModelError(f"Parameter {var} cannot be evaluated: {e}") from None


def run_one(design: dict, var: str, value: float, engine: Engine, steps: int = 201, z0: float = 50.0) -> TuneRow:
    d = with_value(design, var, value)
    s = evaluate_design(d)
    res = engine.sweep(d, SweepRequest(s.f_start, s.f_stop, steps))
    f, db, bw, z = resonance(res.freqs, z0)
    return TuneRow(value, f, db, bw, z)


def sweep_values(design: dict, var: str, values: Sequence[float], make_engine: Callable[[], Engine],
                 on_row: Optional[Callable[[TuneRow], None]] = None,
                 cancelled: Callable[[], bool] = lambda: False, steps: int = 201, z0: float = 50.0) -> List[TuneRow]:
    rows = []
    for v in values:
        if cancelled():
            break
        r = run_one(design, var, v, make_engine(), steps, z0)
        rows.append(r)
        if on_row:
            on_row(r)
    return rows


def tune(design: dict, var: str, target_mhz: float, make_engine: Callable[[], Engine],
         on_row: Optional[Callable[[TuneRow], None]] = None, cancelled: Callable[[], bool] = lambda: False,
         max_runs: int = 6, tol: float = 0.003, steps: int = 201, z0: float = 50.0,
         max_step: float = 0.3) -> List[TuneRow]:
    """Move ``var`` until the S11 minimum is within ``tol`` (fraction) of the target."""
    s = evaluate_design(design)
    if not s.f_start < target_mhz < s.f_stop:
        raise ModelError("The target must be inside the design's frequency range.")
    x0 = current_value(design, var)
    if x0 == 0:
        raise ModelError("Tuning starts from the parameter's current value, which is 0.")
    rows: List[TuneRow] = []

    def run(x):
        r = run_one(design, var, x, make_engine(), steps, z0)
        rows.append(r)
        if on_row:
            on_row(r)
        return r
    r0 = run(x0)
    if abs(r0.f_res - target_mhz) / target_mhz < tol:
        return rows
    # resonance ~ 1 / length for a first guess
    x1 = x0 * min(max(r0.f_res / target_mhz, 1 - max_step), 1 + max_step)
    while len(rows) < max_runs and not cancelled():
        r1 = run(x1)
        if abs(r1.f_res - target_mhz) / target_mhz < tol:
            break
        df = r1.f_res - r0.f_res
        if df == 0 or x1 == x0:
            break
        x2 = x1 + (target_mhz - r1.f_res) * (x1 - x0) / df
        lim = abs(x1) * max_step
        x2 = min(max(x2, x1 - lim), x1 + lim)
        x0, r0, x1 = x1, r1, x2
    return rows


def best(rows: Sequence[TuneRow], target_mhz: Optional[float] = None) -> Optional[TuneRow]:
    if not rows:
        return None
    if target_mhz is None:
        return min(rows, key=lambda r: r.s11_db)
    return min(rows, key=lambda r: abs(r.f_res - target_mhz))
