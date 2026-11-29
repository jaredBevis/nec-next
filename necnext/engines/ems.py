"""openEMS engine: FDTD for planar, slot and dielectric ("solid") designs.

openEMS is installed separately and found through the folder set in Settings
(or ``OPENEMS_INSTALL_PATH`` / ``PATH``).  NEC Next writes the model XML,
runs the ``openEMS`` binary in a scratch folder, reads the port probes, and
runs ``nf2ff`` for far-field patterns.  No openEMS Python bindings are used.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from typing import Dict, List, Optional, Tuple

import numpy as np

from ..engine import FreqResult, Geometry, RunResult
from ..ems import csx, mesh as meshmod, results
from ..ems.model import ModelError, Solid, evaluate_design, is_solid
from .base import Capabilities, Engine, EngineError, PatternRequest, Progress, SweepRequest

EXE = "openEMS.exe" if os.name == "nt" else "openEMS"
NF2FF_EXE = "nf2ff.exe" if os.name == "nt" else "nf2ff"
TESTED_VERSIONS = ("v0.0.36", "ccb4472")   # versions this XML writer was checked against

_STEP_RE = re.compile(r"Timestep:\s*(\d+).*?\(\s*(-?[\d.]+)dB\)")


def _candidates(folder: str) -> List[str]:
    if not folder:
        return []
    return [os.path.join(folder, EXE), os.path.join(folder, "bin", EXE)]


def find_openems(folder: str = "") -> Optional[str]:
    """Path of the openEMS executable, or None.

    Looks in the configured folder (or its ``bin``), then ``OPENEMS_INSTALL_PATH``,
    then ``PATH`` and the usual Linux install locations.
    """
    for c in _candidates(folder):
        if os.path.isfile(c):
            return c
    if folder:
        return None          # an explicit folder that doesn't hold openEMS: don't guess elsewhere
    for c in _candidates(os.environ.get("OPENEMS_INSTALL_PATH", "")):
        if os.path.isfile(c):
            return c
    w = shutil.which(EXE) or shutil.which("openEMS")
    if w:
        return w
    for c in ("/usr/bin/openEMS", "/usr/local/bin/openEMS", "/opt/openEMS/bin/openEMS",
              os.path.expanduser("~/opt/openEMS/bin/openEMS")):
        if os.path.isfile(c):
            return c
    return None


def find_nf2ff(openems_exe: str) -> Optional[str]:
    c = os.path.join(os.path.dirname(openems_exe), NF2FF_EXE)
    if os.path.isfile(c):
        return c
    return shutil.which(NF2FF_EXE)


def openems_version(exe: str, timeout: float = 20.0) -> str:
    """The version string openEMS prints, e.g. 'v0.0.36' (empty if it can't be run)."""
    try:
        p = subprocess.run([exe, "--help"], capture_output=True, text=True, timeout=timeout,
                           **_popen_kw())
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"version\s+(\S+)", (p.stdout or "") + (p.stderr or ""))
    return m.group(1) if m else ""


def _popen_kw() -> dict:
    return {"creationflags": 0x08000000} if os.name == "nt" else {}


def _env(exe: str) -> dict:
    env = dict(os.environ)
    d = os.path.dirname(exe)
    if os.name == "nt":
        env["PATH"] = d + os.pathsep + env.get("PATH", "")
    else:
        lib = os.path.join(os.path.dirname(d), "lib")
        if os.path.isdir(lib):
            env["LD_LIBRARY_PATH"] = lib + os.pathsep + env.get("LD_LIBRARY_PATH", "")
    return env


# --------------------------------------------------------------- run cache
# key -> {"dir", "info", "dumped": [MHz], "log"}; a pattern request at a frequency the
# sweep already recorded only needs the (fast) nf2ff step.
_CACHE: Dict[str, dict] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 4


def _key(s: Solid) -> str:
    blob = json.dumps({"layers": [l.__dict__ for l in s.layers], "metals": [m.__dict__ for m in s.metals],
                       "vias": [v.__dict__ for v in s.vias], "ports": [p.__dict__ for p in s.ports],
                       "blocks": [b.__dict__ for b in s.blocks],
                       "board": s.board, "f": (s.f_start, s.f_stop), "mesh": s.mesh, "bc": s.boundary,
                       "end": s.end_db, "steps": s.max_steps}, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()


def _cache_put(key: str, entry: dict) -> None:
    with _CACHE_LOCK:
        old = _CACHE.pop(key, None)
        if old and old["dir"] != entry["dir"]:
            shutil.rmtree(old["dir"], ignore_errors=True)
        _CACHE[key] = entry
        while len(_CACHE) > _CACHE_MAX:
            k = next(iter(_CACHE))
            shutil.rmtree(_CACHE.pop(k)["dir"], ignore_errors=True)


def clear_cache() -> None:
    with _CACHE_LOCK:
        for e in _CACHE.values():
            shutil.rmtree(e["dir"], ignore_errors=True)
        _CACHE.clear()


# --------------------------------------------------------------- geometry for the 3D view
def solid_geometry(s: Solid) -> Geometry:
    """Solids for the 3D view, in metres.  Each carries ``src`` = (design list, row)
    so the view and the design tables can select each other."""
    g = Geometry()
    x0, y0, x1, y1 = s.board
    for i, l in enumerate(s.layers if s.board[2] > s.board[0] else []):
        g.solids.append({"kind": "box", "name": l.name, "p1": (x0 / 1e3, y0 / 1e3, l.z0 / 1e3),
                         "p2": (x1 / 1e3, y1 / 1e3, l.z1 / 1e3), "eps_r": l.eps_r, "src": ("layers", i)})
    for m in s.metals:
        g.solids.append({"kind": "sheet", "name": m.name, "src": ("metals", m.row),
                         "points": [(px / 1e3, py / 1e3, m.z / 1e3) for px, py in m.points]})
    for i, v in enumerate(s.vias):
        g.solids.append({"kind": "via", "p1": (v.x / 1e3, v.y / 1e3, v.z0 / 1e3), "src": ("vias", i),
                         "p2": (v.x / 1e3, v.y / 1e3, v.z1 / 1e3), "radius": v.radius / 1e3})
    for i, b in enumerate(s.blocks):
        g.solids.append({"kind": "box" if b.shape == "box" else "cylinder", "name": b.name,
                         "p1": tuple(v / 1e3 for v in b.p0), "p2": tuple(v / 1e3 for v in b.p1),
                         "radius": b.radius / 1e3, "eps_r": b.eps_r, "src": ("dielectrics", i)})
    for i, p in enumerate(s.ports):
        g.solids.append({"kind": "port", "name": p.name, "p1": tuple(v / 1e3 for v in p.a),
                         "p2": tuple(v / 1e3 for v in p.b), "src": ("ports", i)})
    return g


class EmsEngine(Engine):
    name = "openEMS"
    caps = Capabilities(substrates=True, broadband_sweep=True)

    def __init__(self, folder: str = "", progress: Optional[Progress] = None, threads: int = 0):
        super().__init__(progress)
        self.folder = folder
        self.exe = find_openems(folder)
        self.threads = threads
        self._proc: Optional[subprocess.Popen] = None

    @classmethod
    def available(cls, path: str = "") -> Tuple[bool, str]:
        exe = find_openems(path)
        if not exe:
            if path:
                return False, (f"openEMS was not found in {path}. Choose the folder that holds "
                               f"{EXE} under Tools ▸ Settings.")
            return False, ("openEMS is not set up. Install it and set its folder under "
                           "Tools ▸ Settings (see Help ▸ Installing openEMS).")
        if not find_nf2ff(exe):
            return False, f"{NF2FF_EXE} was not found next to {exe}; the openEMS install looks incomplete."
        return True, ""

    # -- helpers ------------------------------------------------------------
    @staticmethod
    def solid(model) -> Solid:
        if isinstance(model, Solid):
            return model
        if not is_solid(model):
            raise EngineError("openEMS runs solid designs only.")
        try:
            return evaluate_design(model)
        except ModelError as e:
            raise EngineError(str(e)) from e

    def _check(self):
        ok, why = self.available(self.folder)
        if not ok:
            raise EngineError(why)

    def _run(self, args: List[str], cwd: str, timeout: float, track: bool) -> str:
        if self.cancelled:
            raise EngineError("Cancelled")
        self._proc = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, env=_env(self.exe), **_popen_kw())
        out: List[str] = []
        end_db = None
        try:
            for line in self._proc.stdout:
                out.append(line)
                if track:
                    m = _STEP_RE.search(line)
                    if m and end_db:
                        db = float(m.group(2))
                        self._report(min(1.0, max(0.0, db / end_db)), f"openEMS: step {m.group(1)}, energy {db:.1f} dB")
                if end_db is None and track:
                    end_db = getattr(self, "_end_db", -40.0)
            self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            raise EngineError("openEMS timed out")
        finally:
            rc = self._proc.returncode if self._proc else -1
            self._proc = None
        if self.cancelled:
            raise EngineError("Cancelled")
        text = "".join(out)
        if rc != 0:
            tail = "\n".join(l for l in text.splitlines()[-8:] if l.strip())
            raise EngineError(f"{os.path.basename(args[0])} failed (exit code {rc}):\n{tail}")
        return text

    def _simulate(self, s: Solid, dump_mhz: List[float], timeout: float, excite: Optional[int] = None) -> dict:
        """Run openEMS (or reuse a cached run that has the wanted near-field dumps).
        ``excite`` drives that port alone (the others terminated), for S parameters."""
        key = _key(s) + ("" if excite is None else f"/port{excite}")
        with _CACHE_LOCK:
            e = _CACHE.get(key)
        if e and all(any(abs(f - g) < 1e-6 for g in e["dumped"]) for f in dump_mhz):
            return e
        self._check()
        m = meshmod.build(s)
        est = meshmod.estimate(s, m)
        d = tempfile.mkdtemp(prefix="necnext_ems_")
        info = csx.write_model(s, m, os.path.join(d, "model.xml"), [f * 1e6 for f in dump_mhz] or None,
                               excite_port=excite)
        self._end_db = s.end_db
        self._report(0.0, f"openEMS: {est['cells']:,} cells, about {est['memory_mb']:.0f} MB")
        args = [self.exe, "model.xml"]
        if self.threads:
            args.append(f"--numThreads={self.threads}")
        try:
            log = self._run(args, d, timeout, track=True)
        except EngineError:
            shutil.rmtree(d, ignore_errors=True)
            raise
        entry = {"dir": d, "info": info, "dumped": list(dump_mhz), "log": log, "mesh": m, "estimate": est}
        _cache_put(key, entry)
        return entry

    @staticmethod
    def _warnings(log: str) -> List[str]:
        w = []
        if "Max. number of timesteps was reached" in log:
            w.append("openEMS stopped at the step limit before the energy decayed: results may be inaccurate. "
                     "Raise the step limit or narrow the frequency range.")
        for l in log.splitlines():
            if "Warning" in l and "timesteps was reached" not in l:
                w.append(l.strip())
        return w[:10]

    # -- engine API ---------------------------------------------------------
    def geometry(self, model) -> RunResult:
        s = self.solid(model)
        return RunResult([], solid_geometry(s), "")

    def sweep(self, model, req: SweepRequest) -> RunResult:
        s = self.solid(model)
        s.f_start, s.f_stop = float(req.f_start), float(req.f_stop)
        steps = max(2, int(req.steps))
        freqs = list(np.linspace(s.f_start, s.f_stop, steps))
        dump = []
        if getattr(req, "pattern_freq", None):
            # record near fields at the pattern frequency and at 11 points across the band, so a
            # pattern at any of them needs only the fast nf2ff step later
            band = [float(f) for f in np.linspace(s.f_start, s.f_stop, 11)]
            dump = sorted(set([float(req.pattern_freq)] + band))
        e = self._simulate(s, dump, timeout=24 * 3600)
        try:
            frs = results.sweep_results(e["dir"], e["info"], freqs)
        except (OSError, ValueError) as ex:
            raise EngineError(f"Could not read the openEMS port results: {ex}") from ex
        res = RunResult(frs, solid_geometry(s), e["log"], self._warnings(e["log"]))
        res.extra = {"dumped": list(e["dumped"])}
        if dump:
            pf = float(req.pattern_freq)
            pat = self._pattern_from(e, s, pf, 5.0)
            k = int(np.argmin([abs(f.freq - pf) for f in frs]))
            frs[k].pattern = pat.freqs[0].pattern
            res.extra["pattern"] = pat
        return res

    def s_params(self, model, f_start: float, f_stop: float, steps: int = 201):
        """S matrix (ports x ports x freqs) from one run per port, each port driven alone.
        Returns (freqs in MHz, S, run log of the last run)."""
        s = self.solid(model)
        s.f_start, s.f_stop = float(f_start), float(f_stop)
        freqs = list(np.linspace(s.f_start, s.f_stop, max(2, int(steps))))
        n = len(s.ports)
        S = np.zeros((n, n, len(freqs)), dtype=complex)
        log = ""
        for j in range(n):
            if self.cancelled:
                raise EngineError("Cancelled")
            self._report(None, f"openEMS: driving port {j + 1} of {n}")
            e = self._simulate(s, [], timeout=24 * 3600, excite=j)
            try:
                S[:, j, :] = results.s_column(e["dir"], e["info"], j, freqs)
            except (OSError, ValueError) as ex:
                raise EngineError(f"Could not read the openEMS port results: {ex}") from ex
            log = e["log"]
        return freqs, S, log

    def pattern(self, model, req: PatternRequest) -> RunResult:
        s = self.solid(model)
        lo, hi = getattr(req, "f_range", None) or (s.f_start, s.f_stop)
        s.f_start, s.f_stop = float(lo), float(hi)
        if not s.f_start <= req.freq <= s.f_stop:
            raise EngineError(f"{req.freq:g} MHz is outside the simulated range "
                              f"{s.f_start:g} to {s.f_stop:g} MHz.")
        e = self._simulate(s, [float(req.freq)], timeout=24 * 3600)
        return self._pattern_from(e, s, float(req.freq), req.step)

    def _pattern_from(self, e: dict, s: Solid, f_mhz: float, step: float) -> RunResult:
        nf2ff = find_nf2ff(self.exe or find_openems(self.folder) or "")
        if not nf2ff:
            raise EngineError("nf2ff was not found next to openEMS.")
        d = e["dir"]
        theta = np.arange(0.0, 180.0 + 1e-9, step)
        phi = np.arange(0.0, 360.0 + 1e-9, step)
        tag = f"{f_mhz:.6f}_{step:g}".replace(".", "p")
        out = f"ff_{tag}.h5"
        if not os.path.exists(os.path.join(d, out)):
            (bx0, by0, _), (bx1, by1, _) = s.bounds()
            zc = 0.5 * (min(s.levels) + max(s.levels))
            center = [0.5 * (bx0 + bx1) * 1e-3, 0.5 * (by0 + by1) * 1e-3, zc * 1e-3]
            job = f"nf2ff_{tag}.xml"
            csx.write_nf2ff_job(os.path.join(d, job), [f_mhz * 1e6], theta, phi, center, out)
            self._report(None, "nf2ff: far field")
            self._run([nf2ff, job], d, 3600, track=False)
        try:
            nf = results.read_nf2ff(os.path.join(d, out))
        except ImportError:
            raise EngineError("Reading openEMS far fields needs the h5py package "
                              "(pip install h5py, or sudo apt install python3-h5py).") from None
        except (OSError, KeyError) as ex:
            raise EngineError(f"Could not read the far-field result: {ex}") from ex
        frs = results.sweep_results(d, e["info"], [f_mhz])
        fr = frs[0]
        p_acc = fr.input_power
        fr.pattern = results.to_pattern(nf, 0, p_acc)
        prad = nf["freqs"][0]["Prad"]
        fr.radiated_power = prad
        if p_acc > 0:
            fr.efficiency = 100.0 * prad / p_acc
        return RunResult([fr], solid_geometry(s), e["log"], self._warnings(e["log"]))

    def cancel(self) -> None:
        super().cancel()
        p = self._proc
        if p and p.poll() is None:
            p.kill()
