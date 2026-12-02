"""Starting designs for the openEMS engine.

Each template is a solid design whose dimensions are variables, so the
Parameters table tunes it directly.  Dimensions come from standard textbook
formulas (Balanis, "Antenna Theory", ch. 14 for patches) and are starting
points, not finished designs.
"""
from __future__ import annotations

import math
from typing import Callable, Dict

from .model import C0, new_solid


def _patch_dims(f_mhz: float, er: float, h_mm: float):
    """Width and length of a rectangular patch (transmission-line model)."""
    f = f_mhz * 1e6
    lam0 = C0 / f * 1e3
    W = lam0 / 2 * math.sqrt(2 / (er + 1))
    ereff = (er + 1) / 2 + (er - 1) / 2 / math.sqrt(1 + 12 * h_mm / W)
    dL = 0.412 * h_mm * ((ereff + 0.3) * (W / h_mm + 0.264)) / ((ereff - 0.258) * (W / h_mm + 0.8))
    L = lam0 / (2 * math.sqrt(ereff)) - 2 * dL
    return W, L


def _sim(f_lo, f_hi, mesh="normal"):
    return {"f_start": f"{f_lo:g}", "f_stop": f"{f_hi:g}", "mesh": mesh, "boundary": "MUR",
            "end_db": "-40", "max_steps": "60000"}


def probe_patch(f_mhz: float = 2450.0, er: float = 4.3, h: float = 1.6, tan_d: float = 0.02) -> dict:
    W, L = _patch_dims(f_mhz, er, h)
    d = new_solid(f"Probe-fed patch {f_mhz / 1000:g} GHz")
    d["variables"] = {"W": f"{W:.2f}", "L": f"{L:.2f}", "h": f"{h:g}", "feed": f"{L * 0.3:.2f}",
                      "G": f"{max(W, L) * 2:.1f}"}
    d["board"] = {"width": "G", "length": "G"}
    d["layers"] = [{"name": "Substrate", "thickness": "h", "eps_r": f"{er:g}", "tan_d": f"{tan_d:g}"}]
    # resonant length L runs along x; the feed is offset along x from the centre
    d["metals"] = [{"name": "Ground", "level": 0, "shape": "rect", "x": "0", "y": "0", "w": "G", "l": "G"},
                   {"name": "Patch", "level": 1, "shape": "rect", "x": "0", "y": "0", "w": "L", "l": "W"}]
    d["ports"] = [{"name": "Feed", "dir": "z", "x": "-feed", "y": "0", "from": 0, "to": 1, "R": "50"}]
    d["sim"] = _sim(f_mhz * 0.75, f_mhz * 1.25)
    return d


def inset_patch(f_mhz: float = 2450.0, er: float = 4.3, h: float = 1.6, tan_d: float = 0.02) -> dict:
    W, L = _patch_dims(f_mhz, er, h)
    # 50 ohm microstrip width (Hammerstad, W/h > 2 branch)
    B = 377 * math.pi / (2 * 50 * math.sqrt(er))
    w50 = h * 2 / math.pi * (B - 1 - math.log(2 * B - 1) + (er - 1) / (2 * er) * (math.log(B - 1) + 0.39 - 0.61 / er))
    G = max(W, L) * 2
    # The feed notch lowers the resonance about 7% and the inset that gives 50 ohms is about
    # 0.2 L on FR-4; both factors were fitted to openEMS runs, so treat them as starting points.
    L = L * 0.93
    inset = 0.2 * L
    d = new_solid(f"Inset-fed patch {f_mhz / 1000:g} GHz")
    d["variables"] = {"W": f"{W:.2f}", "L": f"{L:.2f}", "h": f"{h:g}", "G": f"{G:.1f}",
                      "wf": f"{w50:.2f}", "inset": f"{inset:.2f}", "gap": "1"}
    d["board"] = {"width": "G", "length": "G"}
    d["layers"] = [{"name": "Substrate", "thickness": "h", "eps_r": f"{er:g}", "tan_d": f"{tan_d:g}"}]
    # patch radiating edges are at x = +-L/2; the feed line enters from -x through an inset notch
    d["metals"] = [
        {"name": "Ground", "level": 0, "shape": "rect", "x": "0", "y": "0", "w": "G", "l": "G"},
        {"name": "Patch", "level": 1, "shape": "polygon", "points": [
            ["-L/2", "-W/2"], ["L/2", "-W/2"], ["L/2", "W/2"], ["-L/2", "W/2"],
            ["-L/2", "wf/2+gap"], ["-L/2+inset", "wf/2+gap"], ["-L/2+inset", "-wf/2-gap"],
            ["-L/2", "-wf/2-gap"]]},
        {"name": "Feed line", "level": 1, "shape": "rect", "x": "(-G/2+1-L/2+inset)/2", "y": "0",
         "w": "(-L/2+inset)-(-G/2+1)", "l": "wf"}]
    d["ports"] = [{"name": "Feed", "dir": "z", "x": "-G/2+1", "y": "0", "from": 0, "to": 1, "R": "50"}]
    d["sim"] = _sim(f_mhz * 0.75, f_mhz * 1.25)
    return d


def slot_dipole(f_mhz: float = 2450.0, er: float = 4.3, h: float = 1.6, tan_d: float = 0.02) -> dict:
    """Centre-fed half-wave slot in a ground plane (Babinet dual of a dipole)."""
    lam0 = C0 / (f_mhz * 1e6) * 1e3
    # a slot over a thin substrate sees much less than (er+1)/2; this fit matched openEMS for FR-4 1.6 mm
    eeff = 1 + (er - 1) * 0.31
    Ls = lam0 / 2 / math.sqrt(eeff)
    d = new_solid(f"Slot dipole {f_mhz / 1000:g} GHz")
    # the centre of a half-wave slot is about 500 ohms: feed off-centre, near the end, for 50 ohms
    d["variables"] = {"Ls": f"{Ls:.2f}", "ws": "2", "h": f"{h:g}", "G": f"{Ls * 1.6:.1f}", "off": "0.8*Ls/2"}
    d["board"] = {"width": "G", "length": "G"}
    d["layers"] = [{"name": "Substrate", "thickness": "h", "eps_r": f"{er:g}", "tan_d": f"{tan_d:g}"}]
    # ground plane on top with a slot along x, built from four rectangles around it
    d["metals"] = [
        {"name": "Ground +y", "level": 1, "shape": "rect", "x": "0", "y": "(G/2+ws/2)/2", "w": "G", "l": "G/2-ws/2"},
        {"name": "Ground -y", "level": 1, "shape": "rect", "x": "0", "y": "-(G/2+ws/2)/2", "w": "G", "l": "G/2-ws/2"},
        {"name": "Ground +x", "level": 1, "shape": "rect", "x": "(G/2+Ls/2)/2", "y": "0", "w": "G/2-Ls/2", "l": "ws"},
        {"name": "Ground -x", "level": 1, "shape": "rect", "x": "-(G/2+Ls/2)/2", "y": "0", "w": "G/2-Ls/2", "l": "ws"}]
    d["ports"] = [{"name": "Feed", "dir": "y", "x": "off", "y": "0", "level": 1, "gap": "ws", "R": "50"}]
    d["sim"] = _sim(f_mhz * 0.6, f_mhz * 1.4)
    return d


def printed_ifa(f_mhz: float = 2450.0, er: float = 4.3, h: float = 1.6, tan_d: float = 0.02) -> dict:
    """Printed inverted-F antenna at the edge of a ground plane (2.4 GHz module style)."""
    lam0 = C0 / (f_mhz * 1e6) * 1e3
    eeff = (er + 1) / 2
    La = lam0 / 4 / math.sqrt(eeff) * 1.05
    d = new_solid(f"Printed inverted-F {f_mhz / 1000:g} GHz")
    d["variables"] = {"La": f"{La:.2f}", "Ha": "5", "w": "1", "Sf": "4.3", "h": f"{h:g}",
                      "Bw": "30", "Bl": "40", "Kl": "8"}
    # board: ground region from y=-Bl/2 to Bl/2-Kl, antenna keep-out strip of length Kl at the top
    d["board"] = {"width": "Bw", "length": "Bl"}
    d["layers"] = [{"name": "FR-4", "thickness": "h", "eps_r": f"{er:g}", "tan_d": f"{tan_d:g}"}]
    top = "Bl/2-Kl"
    d["metals"] = [
        {"name": "Ground bottom", "level": 0, "shape": "rect", "x": "0", "y": f"(-Bl/2+{top})/2",
         "w": "Bw", "l": f"{top}+Bl/2"},
        {"name": "Ground top", "level": 1, "shape": "rect", "x": "0", "y": f"(-Bl/2+{top})/2",
         "w": "Bw", "l": f"{top}+Bl/2"},
        {"name": "Short", "level": 1, "shape": "track", "width": "w",
         "points": [["-Bw/2+2", f"{top}"], ["-Bw/2+2", f"{top}+Ha"]]},
        {"name": "Radiator", "level": 1, "shape": "track", "width": "w",
         "points": [["-Bw/2+2", f"{top}+Ha"], ["-Bw/2+2+La", f"{top}+Ha"]]},
        {"name": "Feed arm", "level": 1, "shape": "track", "width": "w",
         "points": [["-Bw/2+2+Sf", f"{top}+1"], ["-Bw/2+2+Sf", f"{top}+Ha"]]}]
    # stitch the two ground pours together all over: joined along one edge only they
    # form a parallel-plate cavity whose modes put extra dips in S11
    d["vias"] = [{"x": f"-Bw/2+{k}", "y": f"{top}-1", "from": 0, "to": 1, "diameter": "0.6"} for k in (2, 8, 14, 20, 26)]
    d["vias"] += [{"x": f"-Bw/2+{k}", "y": f"{top}-1-{j}*6", "from": 0, "to": 1, "diameter": "0.6"}
                  for j in (1, 2, 3, 4, 5) for k in (2, 8, 14, 20, 26)]
    d["ports"] = [{"name": "Feed", "dir": "y", "x": "-Bw/2+2+Sf", "y": f"{top}+0.5", "level": 1, "gap": "1",
                   "R": "50"}]
    d["sim"] = _sim(f_mhz * 0.7, f_mhz * 1.3)
    return d


def dielectric_resonator(f_mhz: float = 5000.0, er: float = 10.0) -> dict:
    """Cylindrical DRA (HEM11d mode) on a ground plane, fed by a probe beside it."""
    # Mongia & Bhartia closed form for HEM11d: k0 a = 6.324/sqrt(er+2) * (0.27 + 0.36 a/2h + 0.02 (a/2h)^2)
    a_over_h = 1.0
    k0a = 6.324 / math.sqrt(er + 2) * (0.27 + 0.36 * a_over_h / 2 + 0.02 * (a_over_h / 2) ** 2)
    lam0 = C0 / (f_mhz * 1e6) * 1e3
    a = k0a / (2 * math.pi / lam0)
    hh = a / a_over_h
    d = new_solid(f"Dielectric resonator {f_mhz / 1000:g} GHz")
    d["variables"] = {"a": f"{a:.2f}", "hd": f"{hh:.2f}", "er": f"{er:g}", "G": f"{a * 8:.1f}",
                      "lp": f"{hh * 0.6:.2f}"}
    d["layers"] = []
    d["metals"] = [{"name": "Ground", "level": 0, "shape": "rect", "x": "0", "y": "0", "w": "G", "l": "G"}]
    d["dielectrics"] = [{"name": "Resonator", "shape": "cylinder", "x": "0", "y": "0", "z": "0",
                         "r": "a", "h": "hd", "eps_r": "er", "tan_d": "0.0002"}]
    # vertical probe touching the resonator side: a 0.5 mm port gap at the ground, then a wire to lp
    d["vias"] = [{"x": "a+0.3", "y": "0", "z0": "0.5", "z1": "lp", "diameter": "0.6"}]
    d["ports"] = [{"name": "Feed", "dir": "z", "x": "a+0.3", "y": "0", "z0": "0", "z1": "0.5", "R": "50"}]
    d["sim"] = _sim(f_mhz * 0.7, f_mhz * 1.3)
    return d


def strip_dipole(f_mhz: float = 2450.0) -> dict:
    """Half-wave strip dipole in free space: compare with NEC2c (a strip of width w ~ a wire of radius w/4)."""
    lam0 = C0 / (f_mhz * 1e6) * 1e3
    d = new_solid(f"Strip dipole {f_mhz / 1000:g} GHz")
    d["variables"] = {"len": f"{lam0 * 0.47:.2f}", "w": "2", "gap": "1"}
    d["layers"] = []
    d["metals"] = [{"name": "Arm -x", "level": 0, "shape": "rect", "x": "-(len/2+gap/2)/2", "y": "0",
                    "w": "len/2-gap/2", "l": "w"},
                   {"name": "Arm +x", "level": 0, "shape": "rect", "x": "(len/2+gap/2)/2", "y": "0",
                    "w": "len/2-gap/2", "l": "w"}]
    d["ports"] = [{"name": "Feed", "dir": "x", "x": "0", "y": "0", "level": 0, "gap": "gap", "R": "73"}]
    d["sim"] = _sim(f_mhz * 0.6, f_mhz * 1.4)
    return d


def patch_array(f_mhz: float = 2450.0, er: float = 4.3, h: float = 1.6, tan_d: float = 0.02) -> dict:
    """Two probe-fed patches half a wavelength apart along y, each with its own port.
    ``dphi`` is the phase of port 2 relative to port 1: the beam swings away from the
    leading element, by asin(dphi / 180 * lambda / (2 d)) for spacing d."""
    W, L = _patch_dims(f_mhz, er, h)
    lam0 = C0 / (f_mhz * 1e6) * 1e3
    d = new_solid(f"Two-patch array {f_mhz / 1000:g} GHz")
    d["variables"] = {"W": f"{W:.2f}", "L": f"{L:.2f}", "h": f"{h:g}", "feed": f"{L * 0.3:.2f}",
                      "d": f"{lam0 / 2:.2f}", "dphi": "0", "Gx": f"{2 * L:.1f}", "Gy": f"d+{2 * W:.1f}"}
    d["board"] = {"width": "Gx", "length": "Gy"}
    d["layers"] = [{"name": "Substrate", "thickness": "h", "eps_r": f"{er:g}", "tan_d": f"{tan_d:g}"}]
    d["metals"] = [{"name": "Ground", "level": 0, "shape": "rect", "x": "0", "y": "0", "w": "Gx", "l": "Gy"},
                   {"name": "Patch 1", "level": 1, "shape": "rect", "x": "0", "y": "-d/2", "w": "L", "l": "W"},
                   {"name": "Patch 2", "level": 1, "shape": "rect", "x": "0", "y": "d/2", "w": "L", "l": "W"}]
    d["ports"] = [{"name": "Feed 1", "dir": "z", "x": "-feed", "y": "-d/2", "from": 0, "to": 1, "R": "50",
                   "amplitude": "1", "phase": "0"},
                  {"name": "Feed 2", "dir": "z", "x": "-feed", "y": "d/2", "from": 0, "to": 1, "R": "50",
                   "amplitude": "1", "phase": "dphi"}]
    d["sim"] = _sim(f_mhz * 0.75, f_mhz * 1.25)
    return d


TEMPLATES: Dict[str, Callable[..., dict]] = {
    "Probe-fed patch": probe_patch,
    "Inset-fed patch": inset_patch,
    "Slot dipole": slot_dipole,
    "Printed inverted-F (PIFA/IFA)": printed_ifa,
    "Dielectric resonator (cylinder)": dielectric_resonator,
    "Strip dipole (NEC2c cross-check)": strip_dipole,
    "Two-patch array (phased)": patch_array,
}
