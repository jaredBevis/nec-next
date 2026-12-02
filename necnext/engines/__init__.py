"""Simulation engines.

NEC2c is the default engine and handles NEC decks and wire designs.  Further
engines (openEMS for planar / dielectric designs) register here and are picked
by the type of model being simulated, never per run.
"""
from __future__ import annotations

from .base import (Capabilities, Engine, EngineError, PatternRequest, Progress,  # noqa: F401
                   SweepRequest)
from .ems import EmsEngine  # noqa: F401
from .nec import NecEngine  # noqa: F401


def engine_for(model) -> type:
    """The engine class that simulates ``model``."""
    from ..deck import Deck
    from ..ems.model import Solid, is_solid
    if isinstance(model, Deck):
        return NecEngine
    if is_solid(model) or isinstance(model, Solid):
        return EmsEngine
    kind = getattr(model, "engine_name", None)
    raise EngineError(f"No engine for this model ({kind or type(model).__name__}).")
