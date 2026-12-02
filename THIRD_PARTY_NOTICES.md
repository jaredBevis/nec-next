# Third-party components and licences

NEC Next is © 2026 KB6JRD and is licensed under the **GNU General Public License v3.0 or later** (`LICENSE`).
This file lists every outside component that NEC Next ships, imports or runs, and how each is used.

## Shipped in this repository

| Component | Where | Licence | Notes |
|---|---|---|---|
| **nec2c 1.3.1** by Neoklis Kyriazis (5B4AZ), maintained at https://github.com/KJ7LNW/nec2c | `bin/windows/nec2c.exe`, full source in `bin/windows/nec2c-src/` | GPL-3.0 (`bin/windows/NEC2C-COPYING.txt`, `bin/windows/nec2c-src/COPYING`) | The Windows binary is built from the included source plus `windows-port.patch` (build steps in `BUILD.txt`). It is statically linked with the MinGW-w64 runtime (public domain / ZPL) and libgcc (GPL-3.0 with the GCC Runtime Library Exception), neither of which adds conditions. NEC-2 itself came from Lawrence Livermore National Laboratory. |
| **KiCad board reader** from pcb-fem, © 2026 Jared (jaredBevis), https://github.com/jaredBevis/pcb-fem | `necnext/ems/kicad_pcb.py` | LGPL-2.1-or-later upstream; used here under GPL-3.0-or-later as LGPL-2.1 section 3 allows | Vendored unchanged apart from the header. |

## Python packages (installed by pip or apt, not shipped)

| Component | Licence | Use |
|---|---|---|
| Qt for Python: **PySide6** / Qt 6 | LGPL-3.0 (Qt: LGPL-3.0) | GUI (default on Windows). Used as an unmodified, dynamically loaded library, so users can replace it. |
| **PyQt5 / PyQt6** (alternative) | GPL-3.0 | GUI (Linux apt packages). Compatible with NEC Next's GPL-3.0-or-later. |
| **pyqtgraph** | MIT | Plots and the 3D view |
| **NumPy** | BSD-3-Clause | Numerics |
| **PyOpenGL** (optional) | BSD-3-Clause style | Hardware 3D view |
| **h5py** (optional, advanced mode) | BSD-3-Clause; its wheels bundle **HDF5** (BSD-3-Clause style) | Reads openEMS field and port files |

## Programs run as separate processes (installed separately, not shipped)

| Component | Licence | Use |
|---|---|---|
| **openEMS** (https://openems.de) | GPL-3.0 | FDTD engine in advanced mode. NEC Next writes a CSXCAD XML model, runs the `openEMS` program and reads the files it writes; no openEMS code is copied or linked. |
| **CSXCAD**, **nf2ff** and the libraries of the openEMS release (fparser, tinyxml, VTK, CGAL, Boost, HDF5) | LGPL-3.0 (CSXCAD, fparser), GPL-3.0 (nf2ff), zlib, BSD, BSL-1.0, GPL/LGPL | Part of the openEMS install. Their notices come with that install (`docs/INSTALL_OPENEMS.md` says where to get it). |
| **nec2c** on Linux and macOS | GPL-3.0 | Installed from the distribution's package (`apt install nec2c`, `brew install nec2c`). |

## If you redistribute NEC Next

- Include `LICENSE`, this file, and the source (this repository satisfies that).
- If you ship the Windows `nec2c.exe`, keep `bin/windows/nec2c-src/` and `NEC2C-COPYING.txt` with it.
- If you make a one-file or frozen build that bundles PySide6/Qt, keep the Qt libraries as separate, replaceable shared libraries and include the LGPL-3.0 text, or bundle PyQt (GPL-3.0) instead.
- If you bundle openEMS, include its licence texts and source offer as its release does.
