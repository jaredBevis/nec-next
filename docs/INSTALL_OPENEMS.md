# Installing openEMS for advanced mode

NEC Next simulates wire antennas with NEC2c, which it ships with or installs for you.
Planar, slot and dielectric antennas (patches, printed inverted-F, slots, dielectric
resonators) need a second engine, **openEMS**, a free FDTD field solver. You install
openEMS yourself, once, and then tell NEC Next where it is, the same way FreeCAD is
pointed at ElmerSolver.

When it is set up, **Tools ▸ Settings ▸ openEMS** shows a green "Found …" line and you
can tick **Advanced mode**. NEC Next never changes your openEMS install.

NEC Next needs two programs from openEMS, `openEMS` and `nf2ff`, plus the Python
package `h5py` to read far-field results. It does **not** use openEMS's own Python
bindings, so the openEMS version doesn't have to match your Python version.

Tested with openEMS v0.0.36 and the current development version (late 2026).

---

## Windows 10 / 11 (64-bit)

1. Open the openEMS releases page:
   <https://github.com/thliebig/openEMS-Project/releases>
2. Download the **64-bit Windows zip** of the latest release (its name starts with
   `openEMS` and ends in `win64.zip` or `x64…zip`).
3. Unzip it to a folder of your choice, for example `C:\openEMS`. Inside you should
   see `openEMS.exe` and `nf2ff.exe` next to many `.dll` files. Keep them together.
4. Add `h5py` to NEC Next's Python environment. In the NEC Next folder, open a
   Command Prompt and run:

   ```bat
   .venv\Scripts\python -m pip install h5py
   ```

   (If you installed NEC Next with `install_windows.bat` after this release, h5py is
   already there.)
5. Start NEC Next, open **Tools ▸ Settings**, and under **openEMS** click **Browse…**
   and pick the folder from step 3 (the one that contains `openEMS.exe`).
6. Click **Test**. You should see *Found C:\openEMS\openEMS.exe (version …)*.
7. Tick **Advanced mode** and click OK.

**Check it works:** File ▸ Examples ▸ openEMS designs ▸ *Probe-fed patch*, then
press **Run** (F5). A 2.45 GHz FR-4 patch takes well under a minute on a recent PC and
should show an SWR dip near 2.4 GHz.

**If it doesn't work**

| What you see | What to do |
| --- | --- |
| "openEMS was not found in …" | The folder must directly contain `openEMS.exe`. Pick the inner folder if the zip made two levels. |
| "nf2ff.exe was not found next to …" | The zip was only partly extracted. Extract all of it again. |
| openEMS fails with a missing `.dll` | Install the Microsoft Visual C++ Redistributable (x64) from Microsoft, then try again. Don't move `openEMS.exe` away from its DLLs. |
| "Reading openEMS far fields needs the h5py package" | Do step 4. |
| Windows Defender / SmartScreen blocks it | Right-click the zip ▸ Properties ▸ *Unblock* before extracting. |

**Upgrading / removing:** unzip the new release to a new folder and point Settings at
it, or delete the folder. Nothing else is installed.

---

## Linux: Debian 12+ and other distributions with an `openems` package

Debian (bookworm and later) packages openEMS:

```sh
sudo apt update
sudo apt install openems python3-h5py
```

or run NEC Next's installer with the advanced option, which does the same:

```sh
./install_linux.sh --advanced
```

NEC Next finds `/usr/bin/openEMS` by itself, so leave the openEMS folder in Settings
blank. Open **Tools ▸ Settings**, click **Test**, tick **Advanced mode**.

Distribution packages can lag behind upstream. If the Test button says the version is
untested, results should still be fine; please report any problems.

## Linux: Ubuntu, Linux Mint and others without a package

Ubuntu 24.04 does not package openEMS, so build it from source. NEC Next includes a
script that installs the build tools and builds openEMS into `~/opt/openEMS`
(about 10 to 20 minutes, 1.5 GB of disk during the build):

```sh
./build_openems_linux.sh
```

It runs these steps, which you can also do by hand:

```sh
sudo apt install build-essential cmake git libhdf5-dev libvtk9-dev libcgal-dev \
     libtinyxml-dev libexpat1-dev zlib1g-dev libboost-thread-dev libboost-system-dev \
     libboost-date-time-dev libboost-serialization-dev libboost-chrono-dev \
     libboost-program-options-dev python3-h5py
git clone --recursive https://github.com/thliebig/openEMS-Project.git
cd openEMS-Project
mkdir build && cd build
cmake .. -DCMAKE_INSTALL_PREFIX="$HOME/opt/openEMS" -DBUILD_APPCSXCAD=NO
make -j"$(nproc)"
```

NEC Next looks in `~/opt/openEMS/bin` automatically. If you install elsewhere, set the
folder in Settings to the one holding `openEMS` (or its parent).

**Other distributions** (Fedora, Arch, openSUSE): install the same libraries with your
package manager (HDF5, VTK, CGAL, TinyXML, Boost, CMake), then build as above.

---

## Raspberry Pi

Use **64-bit Raspberry Pi OS** (bookworm or later) on a Pi 4 or Pi 5 with at least
4 GB of RAM. Check with `uname -m`: it must say `aarch64`. The 32-bit OS is not
supported.

```sh
sudo apt update
sudo apt install openems python3-h5py
```

or `./install_linux.sh --advanced`. Then Settings ▸ Test ▸ Advanced mode, as on Linux.

**What to expect:** FDTD is heavy. NEC Next shows an estimate (cells, memory, time)
in the openEMS tab before you run. On a Pi:

* use the **coarse** mesh while you explore and **normal** for final numbers;
* keep models small: one antenna, a cropped board, not a whole PCB;
* a patch or printed inverted-F on the coarse mesh is roughly ten times slower than on
  a desktop PC, so seconds become minutes;
* close other programs; a model that needs more memory than the Pi has will fail.

---

## Python package `h5py`

`h5py` reads the far-field (pattern) files. Without it, SWR and Smith charts still
work but patterns fail with a clear message.

| Platform | Command |
| --- | --- |
| Windows (NEC Next venv) | `.venv\Scripts\python -m pip install h5py` |
| Debian / Ubuntu / Raspberry Pi OS | `sudo apt install python3-h5py` |
| Any other Python | `python3 -m pip install h5py` |

## Licences

openEMS is GPL-3.0 and CSXCAD is LGPL-3.0. NEC Next (GPL-3.0-or-later) runs them as
separate programs and does not ship them.
