"""NEC2 engine: nec2c run on generated decks (the default engine)."""
from __future__ import annotations

from typing import Optional, Tuple

from ..deck import Deck, Ground, build_geometry_deck, build_pattern_deck, build_sweep_deck
from ..engine import NecError, RunResult, Runner, find_nec2c
from .base import Capabilities, Engine, EngineError, PatternRequest, Progress, SweepRequest


class NecEngine(Engine):
    name = "NEC2c"
    caps = Capabilities(ground_models=True, lumped_loads=True, transmission_lines=True,
                        segment_currents=True)

    def __init__(self, exe: Optional[str] = None, progress: Optional[Progress] = None):
        super().__init__(progress)
        self.runner = Runner(exe or find_nec2c())

    @classmethod
    def available(cls, exe: str = "") -> Tuple[bool, str]:
        if find_nec2c(exe):
            return True, ""
        return False, ("nec2c was not found. Install it (Raspberry Pi / Linux: sudo apt install nec2c) "
                       "or set its location under Tools ▸ Settings.")

    def _run(self, text: str) -> RunResult:
        try:
            return self.runner.run(text)
        except NecError as e:
            raise EngineError(str(e)) from e

    def geometry(self, model: Deck) -> RunResult:
        return self._run(build_geometry_deck(model))

    def sweep(self, model: Deck, req: SweepRequest) -> RunResult:
        ground = req.ground if isinstance(req.ground, Ground) else Ground("free")
        return self._run(build_sweep_deck(model, ground, req.f_start, req.f_stop, req.steps,
                                          req.with_gain, req.gain_step))

    def pattern(self, model: Deck, req: PatternRequest) -> RunResult:
        ground = req.ground if isinstance(req.ground, Ground) else Ground("free")
        return self._run(build_pattern_deck(model, ground, req.freq, req.step))

    def cancel(self) -> None:
        super().cancel()
        self.runner.cancel()
