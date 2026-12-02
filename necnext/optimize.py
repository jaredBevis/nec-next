"""Tuning and optimization over design variables, for both engines.

A *model* wraps one design (an openEMS solid design, a wire-builder design, or
a raw NEC deck with SY variables) and knows how to read and change its
variables and how to run it.  On top of that:

* ``tune``: one variable, secant method, put the S11 minimum on a frequency;
* ``optimize``: several variables with bounds, bounded Nelder-Mead, against a
  weighted list of goals: SWR at or below a target across one or more bands,
  gain at or above a target, front-to-back at or above a target.

The cost is a weighted sum of squared shortfalls, so it is 0 once every goal is
met.  Each goal is normalised (SWR excess, dB short) so weights compare.
"""
from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .engine import FreqResult, pattern_metrics
from .engines.base import Engine, EngineError, PatternRequest, SweepRequest

SWR_CAP = 20.0


class OptimizeError(Exception):
    pass


# ------------------------------------------------------------------ models
class Model:
    """Adapter over one design.  Subclasses implement the three hooks."""

    kind = "model"
    fast = True          # runs take milliseconds (NEC2c) rather than seconds (openEMS)

    def __init__(self, design, make_engine: Callable[[], Engine]):
        self.design = design
        self.make_engine = make_engine

    # variables
    def variables(self) -> List[str]:
        raise NotImplementedError

    def values(self, design=None) -> Dict[str, float]:
        raise NotImplementedError

    def with_values(self, vals: Dict[str, float]):
        raise NotImplementedError

    def set_values(self, vals: Dict[str, float]) -> None:
        """Change the wrapped design in place (used by Apply in the windows)."""
        raise NotImplementedError

    # runs
    def sweep(self, design, f_lo: float, f_hi: float, steps: int) -> List[FreqResult]:
        raise NotImplementedError

    def pattern(self, design, freq: float) -> dict:
        """pattern_metrics at freq."""
        raise NotImplementedError

    def freq_range(self) -> Tuple[float, float]:
        raise NotImplementedError


def _fmt(v: float) -> str:
    return f"{v:.6g}"


class SolidModel(Model):
    kind = "openEMS"
    fast = False
    # a frequency whose far field the sweep should record, so a gain goal there needs
    # only the fast nf2ff step instead of a second FDTD run
    want_pattern: Optional[float] = None

    def variables(self):
        return list((self.design.get("variables") or {}).keys())

    def values(self, design=None):
        from .ems.model import ModelError, evaluate_design
        try:
            return dict(evaluate_design(design or self.design).symbols)
        except ModelError as e:
            raise OptimizeError(str(e)) from None

    def with_values(self, vals):
        d = copy.deepcopy(self.design)
        d.setdefault("variables", {}).update({k: _fmt(v) for k, v in vals.items()})
        return d

    def set_values(self, vals):
        self.design.setdefault("variables", {}).update({k: _fmt(v) for k, v in vals.items()})

    def freq_range(self):
        from .ems.model import evaluate_design
        s = evaluate_design(self.design)
        return s.f_start, s.f_stop

    def sweep(self, design, f_lo, f_hi, steps):
        lo, hi = self.freq_range()
        # openEMS: one run covers the design's whole range; take the band out of it
        pf = self.want_pattern if self.want_pattern and lo <= self.want_pattern <= hi else None
        res = self.make_engine().sweep(design, SweepRequest(lo, hi, max(steps, 201), pattern_freq=pf))
        return [fr for fr in res.freqs if f_lo - 1e-9 <= fr.freq <= f_hi + 1e-9] or res.freqs

    def pattern(self, design, freq):
        res = self.make_engine().pattern(design, PatternRequest(freq, 5.0, None, self.freq_range()))
        return pattern_metrics(res.freqs[0].pattern)


class BuilderModel(Model):
    """A wire-builder design (variables are a list of [name, expression])."""
    kind = "NEC2c"

    def __init__(self, design, make_engine, ground=None, f_max: float = 30.0, f_center: Optional[float] = None,
                 f_range: Tuple[float, float] = (1.0, 30.0)):
        super().__init__(design, make_engine)
        self.ground = ground
        self.f_max = f_max          # fixes the segmentation for every run of an optimization
        self.f_center = f_center
        self.f_range = f_range

    def variables(self):
        return [n for n, _e in self.design.get("variables", [])]

    def values(self, design=None):
        from .deck import DeckError, evaluate
        syms: Dict[str, float] = {}
        for n, e in (design or self.design).get("variables", []):
            try:
                syms[n] = evaluate(e, syms)
            except DeckError as ex:
                raise OptimizeError(f"Variable {n}: {ex}") from None
        return syms

    def with_values(self, vals):
        d = copy.deepcopy(self.design)
        d["variables"] = [[n, _fmt(vals[n]) if n in vals else e] for n, e in d.get("variables", [])]
        return d

    def set_values(self, vals):
        self.design["variables"] = [[n, _fmt(vals[n]) if n in vals else e]
                                    for n, e in self.design.get("variables", [])]

    def freq_range(self):
        return self.f_range

    def _deck(self, design):
        from . import builder as B
        from .deck import Deck
        try:
            gen = B.generate(design, self.f_max, self.f_center, [])
        except B.BuildError as e:
            raise OptimizeError(str(e)) from None
        return Deck(gen.deck_text)

    def sweep(self, design, f_lo, f_hi, steps):
        res = self.make_engine().sweep(self._deck(design), SweepRequest(f_lo, f_hi, steps, ground=self.ground))
        return res.freqs

    def pattern(self, design, freq):
        res = self.make_engine().pattern(self._deck(design), PatternRequest(freq, 5.0, self.ground))
        return pattern_metrics(res.freqs[0].pattern)


_SY_RE = re.compile(r"^(\s*SY\s+)(.*)$", re.I)


class DeckModel(Model):
    """A raw NEC deck; its SY lines are the variables."""
    kind = "NEC2c"

    def __init__(self, text: str, make_engine, ground=None, f_range: Tuple[float, float] = (1.0, 30.0)):
        super().__init__(text, make_engine)
        self.ground = ground
        self.f_range = f_range

    def variables(self):
        from .deck import Deck
        return [v.name for v in Deck(self.design).variables]

    def values(self, design=None):
        from .deck import Deck
        dk = Deck(design if design is not None else self.design)
        if dk.errors:
            raise OptimizeError(str(dk.errors[0]))
        return dict(dk.symbols)

    def with_values(self, vals):
        out = []
        for line in self.design.splitlines():
            m = _SY_RE.match(line)
            if m:
                body, _sep, comment = m.group(2).partition("'")
                parts = re.split(r",(?![^(]*\))", body)
                new = []
                for p in parts:
                    if "=" in p:
                        n, e = (s.strip() for s in p.split("=", 1))
                        new.append(f"{n}={_fmt(vals[n])}" if n in vals else f"{n}={e}")
                    elif p.strip():
                        new.append(p.strip())
                line = m.group(1) + ", ".join(new) + (f" '{comment}" if _sep else "")
            out.append(line)
        return "\n".join(out) + ("\n" if self.design.endswith("\n") else "")

    def set_values(self, vals):
        self.design = self.with_values(vals)

    def freq_range(self):
        return self.f_range

    def sweep(self, design, f_lo, f_hi, steps):
        from .deck import Deck
        return self.make_engine().sweep(Deck(design), SweepRequest(f_lo, f_hi, steps, ground=self.ground)).freqs

    def pattern(self, design, freq):
        from .deck import Deck
        res = self.make_engine().pattern(Deck(design), PatternRequest(freq, 5.0, self.ground))
        return pattern_metrics(res.freqs[0].pattern)


# ------------------------------------------------------------------ results helpers
def swr_of(z: complex, z0: float) -> float:
    g = abs((z - z0) / (z + z0)) if z == z else 1.0
    return min((1 + g) / (1 - g), SWR_CAP) if g < 1 else SWR_CAP


def resonance(freqs: Sequence[FreqResult], z0: float = 50.0):
    """(f at the S11 minimum, S11 there in dB, SWR<=2 bandwidth, Z there)."""
    f = np.array([r.freq for r in freqs])
    z = np.array([r.z for r in freqs])
    g = np.abs((z - z0) / (z + z0))
    g = np.where(np.isfinite(g), g, 1.0)
    k = int(np.argmin(g))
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


# ------------------------------------------------------------------ tune (one variable)
@dataclass
class TuneRow:
    value: float
    f_res: float            # MHz, S11 minimum
    s11_db: float
    bw_mhz: float           # SWR <= 2 bandwidth around the minimum (0 when never below 2)
    z: complex


def tune_run(model: Model, var: str, value: float, steps: int = 201, z0: float = 50.0) -> TuneRow:
    d = model.with_values({var: value})
    lo, hi = model.freq_range()
    f, db, bw, z = resonance(model.sweep(d, lo, hi, steps), z0)
    return TuneRow(value, f, db, bw, z)


def tune_sweep(model: Model, var: str, values: Sequence[float], on_row=None,
               cancelled: Callable[[], bool] = lambda: False, steps: int = 201, z0: float = 50.0) -> List[TuneRow]:
    rows = []
    for v in values:
        if cancelled():
            break
        r = tune_run(model, var, v, steps, z0)
        rows.append(r)
        if on_row:
            on_row(r)
    return rows


def tune(model: Model, var: str, target_mhz: float, on_row=None, cancelled: Callable[[], bool] = lambda: False,
         max_runs: int = 8, tol: float = 0.003, steps: int = 201, z0: float = 50.0,
         max_step: float = 0.3) -> List[TuneRow]:
    """Move ``var`` until the S11 minimum is within ``tol`` (a fraction) of the target."""
    lo, hi = model.freq_range()
    if not lo < target_mhz < hi:
        raise OptimizeError("The target must be inside the sweep range.")
    x0 = model.values()[var]
    if x0 == 0:
        raise OptimizeError("Tuning starts from the parameter's current value, which is 0.")
    rows: List[TuneRow] = []

    def run(x):
        r = tune_run(model, var, x, steps, z0)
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


def best_row(rows: Sequence[TuneRow], target_mhz: Optional[float] = None) -> Optional[TuneRow]:
    if not rows:
        return None
    if target_mhz is None:
        return min(rows, key=lambda r: r.s11_db)
    return min(rows, key=lambda r: abs(r.f_res - target_mhz))


# ------------------------------------------------------------------ goals
GOAL_KINDS = {"swr": "SWR at most", "gain": "Gain at least (dBi)", "fb": "Front/back at least (dB)"}


@dataclass
class Goal:
    kind: str                   # "swr" | "gain" | "fb"
    f_lo: float                 # MHz; gain and front/back use f_lo only
    f_hi: float = 0.0
    target: float = 2.0
    weight: float = 1.0
    points: int = 11            # frequencies checked across an SWR band

    def label(self) -> str:
        if self.kind == "swr":
            return f"SWR ≤ {self.target:g} from {self.f_lo:g} to {self.f_hi:g} MHz"
        what = "Gain" if self.kind == "gain" else "Front/back"
        unit = "dBi" if self.kind == "gain" else "dB"
        return f"{what} ≥ {self.target:g} {unit} at {self.f_lo:g} MHz"


@dataclass
class GoalResult:
    goal: Goal
    value: float                # worst SWR in band, or gain / F-B
    penalty: float
    met: bool


@dataclass
class Evaluation:
    values: Dict[str, float]
    cost: float
    goals: List[GoalResult]


def evaluate_goals(model: Model, design, goals: Sequence[Goal], z0: float = 50.0) -> Tuple[float, List[GoalResult]]:
    out = []
    cost = 0.0
    pats: Dict[float, dict] = {}
    if isinstance(model, SolidModel):
        model.want_pattern = next((g.f_lo for g in goals if g.kind != "swr"), None)
    for g in goals:
        if g.kind == "swr":
            frs = model.sweep(design, g.f_lo, max(g.f_hi, g.f_lo), max(2, g.points) if g.f_hi > g.f_lo else 1)
            s = np.array([swr_of(fr.z, z0) for fr in frs]) if frs else np.array([SWR_CAP])
            ex = np.maximum(0.0, s - g.target) / g.target
            # mostly the worst point, with the mean so the whole band keeps improving
            pen = float(0.7 * np.max(ex) ** 2 + 0.3 * np.mean(ex ** 2))
            out.append(GoalResult(g, float(np.max(s)), pen, bool(np.max(s) <= g.target + 1e-9)))
        else:
            if g.f_lo not in pats:
                pats[g.f_lo] = model.pattern(design, g.f_lo)
            m = pats[g.f_lo]
            v = m["gain"] if g.kind == "gain" else min(m["fb"], 60.0)
            short = max(0.0, g.target - v) / 3.0      # 3 dB short counts like SWR 2x over
            out.append(GoalResult(g, float(v), short ** 2, v >= g.target - 1e-9))
        cost += g.weight * out[-1].penalty
    return cost, out


# ------------------------------------------------------------------ optimizer
@dataclass
class VarRange:
    name: str
    lo: float
    hi: float
    integer: bool = False       # only whole numbers (turns, a transformer ratio...)


def optimize(model: Model, ranges: Sequence[VarRange], goals: Sequence[Goal], max_evals: int = 150,
             z0: float = 50.0, on_eval: Optional[Callable[[Evaluation, Evaluation], None]] = None,
             cancelled: Callable[[], bool] = lambda: False, tol: float = 1e-4) -> Tuple[Evaluation, List[Evaluation]]:
    """Bounded Nelder-Mead from the current values.  Stops when every goal is met,
    after ``max_evals`` runs, or when the simplex has shrunk.  Returns (best, history)."""
    if not ranges:
        raise OptimizeError("Choose at least one variable to change.")
    if not goals:
        raise OptimizeError("Add at least one goal.")
    for r in ranges:
        if not r.hi > r.lo:
            raise OptimizeError(f"{r.name}: the upper limit must be above the lower limit.")
        if r.integer and math.ceil(r.lo - 1e-9) > math.floor(r.hi + 1e-9):
            raise OptimizeError(f"{r.name}: there is no whole number between {r.lo:g} and {r.hi:g}.")
    if isinstance(model, BuilderModel):
        # segment for the highest frequency any goal looks at, the same for every run
        model.f_max = max([model.f_max] + [max(g.f_lo, g.f_hi) for g in goals])
    start = model.values()
    names = [r.name for r in ranges]
    lo = np.array([r.lo for r in ranges])
    hi = np.array([r.hi for r in ranges])
    span = hi - lo
    integer = np.array([bool(r.integer) for r in ranges])
    x0 = np.clip((np.array([start[n] for n in names]) - lo) / span, 0.0, 1.0)
    hist: List[Evaluation] = []
    best: List[Optional[Evaluation]] = [None]
    seen: Dict[tuple, float] = {}

    def value(i, ui):
        v = float(lo[i] + ui * span[i])
        if integer[i]:
            v = float(min(max(round(v), math.ceil(lo[i] - 1e-9)), math.floor(hi[i] + 1e-9)))
        return v

    def f(u):
        u = np.clip(u, 0.0, 1.0)
        vals = {n: value(i, u[i]) for i, n in enumerate(names)}
        key = tuple(vals[n] for n in names)
        if integer.any() and key in seen:
            # whole-number variables make plateaus: the same design costs no new run
            return seen[key]
        try:
            cost, gr = evaluate_goals(model, model.with_values(vals), goals, z0)
        except (EngineError, OptimizeError) as e:
            if cancelled():
                raise
            cost, gr = 1e6, [GoalResult(g, float("nan"), 1e6, False) for g in goals]
            if not hist:
                raise OptimizeError(f"The starting design does not run: {e}") from None
        ev = Evaluation(vals, cost, gr)
        seen[key] = cost
        hist.append(ev)
        if best[0] is None or cost < best[0].cost:
            best[0] = ev
        if on_eval:
            on_eval(ev, best[0])
        return cost

    n = len(names)
    step = 0.1
    # a whole-number variable needs a first step of at least one unit to see any change
    unit = np.where(integer, np.minimum(1.0 / span, 0.5), 0.0)
    # Nelder-Mead, restarted from the best point with a fresh simplex while runs are left
    while True:
        before = best[0].cost if best[0] else None
        x0 = _nelder_mead(f, x0, n, np.maximum(step, unit), max_evals, hist, best, cancelled, tol)
        if (best[0].cost == 0 or cancelled() or len(hist) >= max_evals
                or (before is not None and before - best[0].cost < 1e-6 * max(before, 1e-9))):
            break
        x0 = np.clip((np.array([best[0].values[k] for k in names]) - lo) / span, 0.0, 1.0)
        step = max(step * 0.5, 0.02)
    return best[0], hist


def _nelder_mead(f, x0, n, step, max_evals, hist, best, cancelled, tol):
    simplex = [x0]
    steps = np.broadcast_to(np.asarray(step, float), (n,))
    for i in range(n):
        x = x0.copy()
        x[i] = x[i] + steps[i] if x[i] + steps[i] <= 1.0 else x[i] - steps[i]
        simplex.append(x)
    fs = []
    for x in simplex:
        fs.append(f(x))
        if best[0].cost == 0 or cancelled() or len(hist) >= max_evals:
            return x0
    simplex = np.array(simplex)
    fs = np.array(fs)
    while len(hist) < max_evals and not cancelled() and best[0].cost > 0:
        order = np.argsort(fs)
        simplex, fs = simplex[order], fs[order]
        if np.max(np.abs(simplex[1:] - simplex[0])) < tol:
            break
        c = simplex[:-1].mean(axis=0)
        xr = np.clip(c + (c - simplex[-1]), 0, 1)
        fr = f(xr)
        if fr < fs[0]:
            xe = np.clip(c + 2.0 * (c - simplex[-1]), 0, 1)
            fe = f(xe)
            simplex[-1], fs[-1] = (xe, fe) if fe < fr else (xr, fr)
        elif fr < fs[-2]:
            simplex[-1], fs[-1] = xr, fr
        else:
            xc = np.clip(c + 0.5 * (simplex[-1] - c), 0, 1)
            fc = f(xc)
            if fc < fs[-1]:
                simplex[-1], fs[-1] = xc, fc
            else:
                for i in range(1, n + 1):
                    if len(hist) >= max_evals or cancelled():
                        break
                    simplex[i] = simplex[0] + 0.5 * (simplex[i] - simplex[0])
                    fs[i] = f(simplex[i])
    return simplex[int(np.argmin(fs))]


def default_ranges(model: Model, names: Sequence[str], frac: float = 0.2) -> List[VarRange]:
    vals = model.values()
    out = []
    for n in names:
        v = vals[n]
        d = abs(v) * frac or 1.0
        out.append(VarRange(n, v - d, v + d))
    return out
