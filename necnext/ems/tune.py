"""Parameter sweeps and resonance tuning for solid (openEMS) designs.

Thin wrappers over :mod:`necnext.optimize`, which works for both engines.
"""
from __future__ import annotations

import copy
from typing import Callable, List, Optional, Sequence

from .. import optimize as O
from ..engines.base import Engine, SweepRequest  # noqa: F401  (re-exported for callers)
from .model import ModelError, evaluate_design

TuneRow = O.TuneRow
resonance = O.resonance
best = O.best_row


def _model(design: dict, make_engine: Callable[[], Engine]) -> O.SolidModel:
    return O.SolidModel(design, make_engine)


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
    return O.tune_run(_model(design, lambda: engine), var, value, steps, z0)


def sweep_values(design: dict, var: str, values: Sequence[float], make_engine: Callable[[], Engine],
                 on_row=None, cancelled: Callable[[], bool] = lambda: False, steps: int = 201,
                 z0: float = 50.0) -> List[TuneRow]:
    return O.tune_sweep(_model(design, make_engine), var, values, on_row, cancelled, steps, z0)


def tune(design: dict, var: str, target_mhz: float, make_engine: Callable[[], Engine], on_row=None,
         cancelled: Callable[[], bool] = lambda: False, max_runs: int = 6, tol: float = 0.003,
         steps: int = 201, z0: float = 50.0, max_step: float = 0.3) -> List[TuneRow]:
    try:
        return O.tune(_model(design, make_engine), var, target_mhz, on_row, cancelled, max_runs, tol, steps,
                      z0, max_step)
    except O.OptimizeError as e:
        raise ModelError(str(e)) from None
