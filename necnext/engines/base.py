"""Engine interface shared by the simulation back ends.

An engine takes a *model* (a NEC :class:`~necnext.deck.Deck`, or for other
engines their own design object) and returns the engine-neutral result types
from :mod:`necnext.engine` (``RunResult`` / ``FreqResult`` / ``Pattern``), so
the plots and the 3D view never need to know which engine produced them.

A new engine instance is made for every run; ``cancel()`` may be called from
another thread while ``sweep``/``pattern``/``geometry`` is running.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional, Tuple

from ..engine import RunResult

# progress callback: fraction 0..1 (or None when unknown) and a short message
Progress = Callable[[Optional[float], str], None]


class EngineError(Exception):
    """A run failed; the message is shown to the user as is."""


@dataclass
class Capabilities:
    ground_models: bool = False      # real-ground (Sommerfeld / reflection) models
    lumped_loads: bool = False
    transmission_lines: bool = False
    segment_currents: bool = False   # per-segment currents for the 3D overlay
    substrates: bool = False         # dielectric volumes
    broadband_sweep: bool = False    # one run gives the whole sweep


@dataclass
class SweepRequest:
    f_start: float                   # MHz
    f_stop: float                    # MHz
    steps: int
    with_gain: bool = False          # also compute a coarse pattern per frequency
    gain_step: float = 10.0          # degrees
    ground: object = None            # engine-specific ground description
    pattern_freq: Optional[float] = None   # broadband engines: also compute the pattern here (MHz)


@dataclass
class PatternRequest:
    freq: float                      # MHz
    step: float = 5.0                # degrees
    ground: object = None
    f_range: Optional[Tuple[float, float]] = None   # broadband engines: the sweep range to simulate


class Engine:
    """Base class. Subclasses set ``name``/``caps`` and implement the run methods."""

    name: str = "engine"
    caps: Capabilities = Capabilities()

    def __init__(self, progress: Optional[Progress] = None):
        self.progress = progress
        self._cancelled = False

    # -- availability -------------------------------------------------------
    @classmethod
    def available(cls, path: str = "") -> Tuple[bool, str]:
        """(usable, reason) - reason says what is missing when not usable.

        ``path`` is the user's configured location of the solver, if any."""
        return True, ""

    # -- runs ---------------------------------------------------------------
    def geometry(self, model) -> RunResult:
        raise NotImplementedError

    def sweep(self, model, req: SweepRequest) -> RunResult:
        raise NotImplementedError

    def pattern(self, model, req: PatternRequest) -> RunResult:
        raise NotImplementedError

    def cancel(self) -> None:
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def _report(self, frac: Optional[float], msg: str) -> None:
        if self.progress:
            self.progress(frac, msg)
