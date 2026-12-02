"""Write the openEMS / CSXCAD XML model and the nf2ff job file.

Drawing units are millimetres (``DeltaUnit = 1e-3``).  The element and
attribute names follow what CSXCAD's and openEMS's XML readers accept
(``ContinuousStructure::ReadFromXML`` and ``openEMS::ParseFDTDSetup``).
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from typing import List, Optional, Sequence, Tuple

import numpy as np

from .mesh import Mesh
from .model import Solid

EPS0 = 8.8541878128e-12
NF2FF_NAME = "nf2ff"


def _f(v: float) -> str:
    return f"{v:.9g}"


def _box(parent, p1, p2, prio=0):
    b = ET.SubElement(parent, "Box", Priority=str(prio))
    ET.SubElement(b, "P1", X=_f(p1[0]), Y=_f(p1[1]), Z=_f(p1[2]))
    ET.SubElement(b, "P2", X=_f(p2[0]), Y=_f(p2[1]), Z=_f(p2[2]))
    return b


class _Props:
    def __init__(self, parent):
        self.parent = parent
        self.next_id = 0

    def add(self, tag, name, **attrs):
        el = ET.SubElement(self.parent, tag, ID=str(self.next_id), Name=name,
                           **{k: str(v) for k, v in attrs.items()})
        self.next_id += 1
        return el, ET.SubElement(el, "Primitives")


def nf2ff_box(mesh: Mesh) -> Tuple[Tuple[float, float, float], Tuple[float, float, float]]:
    """Recording box a few cells inside the absorbing boundary."""
    k = 4
    lo = (mesh.x[k], mesh.y[k], mesh.z[k])
    hi = (mesh.x[-k - 1], mesh.y[-k - 1], mesh.z[-k - 1])
    return lo, hi


def _cover(lines, c: float, r: float):
    """(lo, hi) spanning c +- r, widened to reach the mesh line nearest to c."""
    lines = np.asarray(lines)
    near = float(lines[int(np.argmin(np.abs(lines - c)))])
    return min(c - r, near), max(c + r, near)


def write_model(s: Solid, mesh: Mesh, path: str, nf2ff_freqs_hz: Optional[Sequence[float]] = None,
                excite_port: Optional[int] = None) -> dict:
    """Write the FDTD model to ``path``.

    ``excite_port`` = index of the only driven port (others terminated), or
    None to drive every port with its own amplitude and phase.
    Returns a description of the probes written, for reading results back.
    """
    f0 = 0.5 * (s.f_start + s.f_stop) * 1e6
    fc = 0.5 * (s.f_stop - s.f_start) * 1e6
    root = ET.Element("openEMS")
    fdtd = ET.SubElement(root, "FDTD", NumberOfTimesteps=str(int(s.max_steps)),
                         endCriteria=_f(10 ** (s.end_db / 10.0)), OverSampling="4")
    ET.SubElement(fdtd, "Excitation", Type="0", f0=_f(f0), fc=_f(fc))
    bc = "MUR" if s.boundary == "MUR" else "PML_8"
    ET.SubElement(fdtd, "BoundaryCond", **{k: bc for k in ("xmin", "xmax", "ymin", "ymax", "zmin", "zmax")})

    csx = ET.SubElement(root, "ContinuousStructure", CoordSystem="0")
    grid = ET.SubElement(csx, "RectilinearGrid", DeltaUnit="0.001", CoordSystem="0")
    for tag, arr in (("XLines", mesh.x), ("YLines", mesh.y), ("ZLines", mesh.z)):
        ET.SubElement(grid, tag, Qty=str(len(arr))).text = ",".join(_f(v) for v in arr)
    ET.SubElement(csx, "BackgroundMaterial", Epsilon="1", Mue="1", Kappa="0", Sigma="0")
    ET.SubElement(csx, "ParameterSet")
    props = _Props(ET.SubElement(csx, "Properties"))

    # substrates
    x0, y0, x1, y1 = s.board
    for i, l in enumerate(s.layers):
        kappa = 2 * math.pi * f0 * EPS0 * l.eps_r * l.tan_d
        el, prims = props.add("Material", f"sub_{i}_{l.name}", Isotropy="1")
        el.insert(0, ET.Element("Property", Epsilon=_f(l.eps_r), Kappa=_f(kappa)))
        _box(prims, (x0, y0, l.z0), (x1, y1, l.z1), prio=0)

    # metals: one property per conductivity
    pec_el, pec = props.add("Metal", "metal")
    for m in s.metals:
        if m.conductivity:
            _el, prims = props.add("ConductingSheet", f"sheet_{m.name}",
                                   Conductivity=_f(m.conductivity), Thickness="3.5e-05")
        else:
            prims = pec
        if m.rect:
            r = m.rect
            _box(prims, (r[0], r[1], m.z), (r[2], r[3], m.z), prio=10)
        else:
            poly = ET.SubElement(prims, "Polygon", Priority="10", Elevation=_f(m.z), NormDir="2",
                                 QtyVertices=str(len(m.points)))
            for (px, py) in m.points:
                ET.SubElement(poly, "Vertex", X1=_f(px), X2=_f(py))
    # vias: a PEC box round the via that always holds at least one mesh line in x and
    # in y.  A cylinder thinner than a cell can miss every grid edge and then does
    # nothing at all, which leaves stitched ground pours unconnected.
    for v in s.vias:
        xa, xb = _cover(mesh.x, v.x, v.radius)
        ya, yb = _cover(mesh.y, v.y, v.radius)
        _box(pec, (xa, ya, v.z0), (xb, yb, v.z1), prio=10)

    # dielectric blocks
    for i, bk in enumerate(s.blocks):
        kappa = 2 * math.pi * f0 * EPS0 * bk.eps_r * bk.tan_d
        el, prims = props.add("Material", f"diel_{i}_{bk.name}", Isotropy="1")
        el.insert(0, ET.Element("Property", Epsilon=_f(bk.eps_r), Kappa=_f(kappa)))
        if bk.shape == "cylinder":
            cx, cy = 0.5 * (bk.p0[0] + bk.p1[0]), 0.5 * (bk.p0[1] + bk.p1[1])
            cyl = ET.SubElement(prims, "Cylinder", Priority="1", Radius=_f(bk.radius))
            ET.SubElement(cyl, "P1", X=_f(cx), Y=_f(cy), Z=_f(bk.p0[2]))
            ET.SubElement(cyl, "P2", X=_f(cx), Y=_f(cy), Z=_f(bk.p1[2]))
        else:
            _box(prims, bk.p0, bk.p1, prio=1)

    # lumped ports, as openEMS's LumpedPort does it.  A port's phase is applied as a time
    # delay of its pulse (exact at the band centre f0): phase +90 deg means it leads, so
    # every other port is delayed relative to the one with the largest phase.
    probes = []
    p_max = max((p.phase for p in s.ports if p.amplitude != 0), default=0.0)
    for n, p in enumerate(s.ports, start=1):
        ny = p.ny
        a, b = tuple(p.a), tuple(p.b)
        sgn = 1.0 if b[ny] > a[ny] else -1.0
        _el, prims = props.add("LumpedElement", f"port_resist_{n}", Direction=str(ny), Caps="1", R=_f(p.R))
        _box(prims, a, b, prio=5)
        driven = (excite_port is None and p.amplitude != 0) or excite_port == n - 1
        if driven:
            amp = p.amplitude if excite_port is None else 1.0
            delay = ((p_max - p.phase) / 360.0) / f0 if excite_port is None else 0.0
            vec = [0.0, 0.0, 0.0]
            vec[ny] = -sgn * amp
            _el, prims = props.add("Excitation", f"port_excite_{n}", Type="0", Number="0", Enabled="1",
                                   Excite=",".join(_f(v) for v in vec), Delay=_f(delay))
            _box(prims, a, b, prio=5)
        _el, prims = props.add("ProbeBox", f"port_ut{n}", Type="0", Weight="-1", NormDir="-1")
        _box(prims, a, b)
        mid = list(a)
        mid[ny] = 0.5 * (a[ny] + b[ny])
        ia, ib = list(a), list(b)
        ia[ny] = ib[ny] = mid[ny]
        _el, prims = props.add("ProbeBox", f"port_it{n}", Type="1", Weight=_f(sgn), NormDir=str(ny))
        _box(prims, ia, ib)
        probes.append({"n": n, "R": p.R, "ut": f"port_ut{n}", "it": f"port_it{n}", "driven": driven})

    if nf2ff_freqs_hz:
        lo, hi = nf2ff_box(mesh)
        for k, typ in (("E", 10), ("H", 11)):
            el, prims = props.add("DumpBox", f"{NF2FF_NAME}_{k}", DumpType=str(typ), DumpMode="1", FileType="1")
            el.insert(0, _fd(nf2ff_freqs_hz))
            for ny in range(3):
                for side in (0, 1):
                    a, b = list(lo), list(hi)
                    if side == 0:
                        b[ny] = a[ny]
                    else:
                        a[ny] = b[ny]
                    _box(prims, a, b)

    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="UTF-8", xml_declaration=True)
    return {"f0": f0, "fc": fc, "ports": probes}


def _fd(freqs):
    e = ET.Element("FD_Samples")
    e.text = ",".join(_f(f) for f in freqs)
    return e


def write_nf2ff_job(path: str, freqs_hz: Sequence[float], theta_deg: Sequence[float], phi_deg: Sequence[float],
                    center_m: Sequence[float], outfile: str, sim_dir_files: Tuple[str, str] = None) -> None:
    """Job file for the ``nf2ff`` program (angles in degrees here, radians in the file)."""
    root = ET.Element("nf2ff", freq=",".join(_f(f) for f in freqs_hz),
                      Center=",".join(_f(c) for c in center_m), Outfile=outfile, Radius="1")
    ET.SubElement(root, "theta").text = ",".join(_f(math.radians(t)) for t in theta_deg)
    ET.SubElement(root, "phi").text = ",".join(_f(math.radians(p)) for p in phi_deg)
    for n in range(6):
        ET.SubElement(root, "Planes", E_Field=f"{NF2FF_NAME}_E_{n}.h5", H_Field=f"{NF2FF_NAME}_H_{n}.h5")
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="UTF-8", xml_declaration=True)
