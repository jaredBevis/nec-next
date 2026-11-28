"""Read openEMS output back into NEC Next's result types."""
from __future__ import annotations

import math
import os
from typing import Dict, List, Optional, Sequence

import numpy as np

from ..engine import FreqResult, Pattern, Source


def load_probe(path: str) -> np.ndarray:
    """(N, 2) array of time [s] and value from an openEMS probe file."""
    rows = []
    with open(path) as f:
        for line in f:
            if line.startswith("%") or not line.strip():
                continue
            rows.append([float(v) for v in line.split()[:2]])
    if not rows:
        raise ValueError(f"{os.path.basename(path)} is empty")
    return np.array(rows)


def dft(t: np.ndarray, v: np.ndarray, freqs_hz: Sequence[float]) -> np.ndarray:
    """Single-sided spectrum of a pulse, as openEMS's DFT_time2freq computes it."""
    f = np.asarray(freqs_hz, dtype=float)
    dt = t[1] - t[0]
    out = np.empty(len(f), dtype=complex)
    for i, fi in enumerate(f):
        out[i] = np.sum(v * np.exp(-2j * np.pi * fi * t))
    return 2 * out * dt


def port_spectra(sim_dir: str, port: dict, freqs_hz: Sequence[float]):
    """Total voltage and current at a lumped port, frequency domain."""
    u = load_probe(os.path.join(sim_dir, port["ut"]))
    i = load_probe(os.path.join(sim_dir, port["it"]))
    return dft(u[:, 0], u[:, 1], freqs_hz), dft(i[:, 0], i[:, 1], freqs_hz)


def port_waves(uf, if_, z_ref: float):
    uinc = 0.5 * (uf + if_ * z_ref)
    iinc = 0.5 * (if_ + uf / z_ref)
    uref = uf - uinc
    p_inc = 0.5 * np.real(uinc * np.conj(iinc))
    p_acc = 0.5 * np.real(uf * np.conj(if_))
    return uinc, uref, p_inc, p_acc


def sweep_results(sim_dir: str, info: dict, freqs_mhz: Sequence[float]) -> List[FreqResult]:
    """One FreqResult per frequency; one Source per port (input impedance U/I)."""
    fh = np.asarray(freqs_mhz) * 1e6
    data = []
    for p in info["ports"]:
        uf, if_ = port_spectra(sim_dir, p, fh)
        data.append((p, uf, if_))
    out = []
    for k, f in enumerate(freqs_mhz):
        fr = FreqResult(freq=float(f))
        p_in = 0.0
        for p, uf, if_ in data:
            z = uf[k] / if_[k] if if_[k] != 0 else complex("nan")
            pw = 0.5 * float(np.real(uf[k] * np.conj(if_[k])))
            p_in += pw
            fr.sources.append(Source(tag=p["n"], seg=0, voltage=complex(uf[k]), current=complex(if_[k]),
                                     z=complex(z), power=pw))
        fr.input_power = p_in
        out.append(fr)
    return out


def read_nf2ff(path: str) -> Dict:
    """Read the nf2ff program's HDF5 result."""
    import h5py
    with h5py.File(path, "r") as h:
        mesh = h["Mesh"]
        theta = np.degrees(np.array(mesh["theta"]))
        phi = np.degrees(np.array(mesh["phi"]))
        grp = h["nf2ff"]
        freq = np.atleast_1d(np.array(grp.attrs["Frequency"]))
        prad = np.atleast_1d(np.array(grp.attrs["Prad"]))
        dmax = np.atleast_1d(np.array(grp.attrs["Dmax"]))
        legacy = "f0_real" in h["/nf2ff/E_theta/FD"]

        def fd(name, n):
            g = h[f"/nf2ff/{name}/FD"]
            if not legacy:
                return np.array(g[f"f{n}"])
            if f"f{n}_real" in g:
                d = np.array(g[f"f{n}_real"]) + 1j * np.array(g[f"f{n}_imag"])
            else:
                d = np.array(g[f"f{n}"])
            return np.swapaxes(d, 0, 1)
        res = []
        for n in range(len(freq)):
            res.append({"freq": float(freq[n]), "E_theta": fd("E_theta", n), "E_phi": fd("E_phi", n),
                        "P_rad": np.real(fd("P_rad", n)), "Prad": float(prad[n]), "Dmax": float(dmax[n])})
    return {"theta": theta, "phi": phi, "freqs": res}


def to_pattern(nf: Dict, n: int, p_acc: Optional[float] = None) -> Pattern:
    """Pattern in dBi: directivity, or gain when the accepted power is known.

    Gain uses the port's accepted power, so it includes dielectric and
    conductor loss (but not mismatch), the same as NEC's power gain.
    """
    r = nf["freqs"][n]
    eth, eph, prad = r["E_theta"], r["E_phi"], r["Prad"]
    # radiation intensity U = |E|^2 / (2 eta0) * r^2, r = 1 m
    eta0 = 376.730313668
    u_th = np.abs(eth) ** 2 / (2 * eta0)
    u_ph = np.abs(eph) ** 2 / (2 * eta0)
    p_ref = p_acc if (p_acc is not None and p_acc > 0) else prad
    with np.errstate(divide="ignore"):
        g_th = 10 * np.log10(np.maximum(4 * np.pi * u_th / p_ref, 1e-30))
        g_ph = 10 * np.log10(np.maximum(4 * np.pi * u_ph / p_ref, 1e-30))
        g_tot = 10 * np.log10(np.maximum(4 * np.pi * (u_th + u_ph) / p_ref, 1e-30))
    floor = -999.99
    g_th = np.maximum(g_th, floor)
    g_ph = np.maximum(g_ph, floor)
    g_tot = np.maximum(g_tot, floor)
    return Pattern(np.round(nf["theta"], 4), np.round(nf["phi"], 4), g_th, g_ph, g_tot,
                   "POWER" if p_ref is not prad and p_acc else "DIRECTIVE")
