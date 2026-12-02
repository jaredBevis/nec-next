#!/bin/sh
# Build openEMS from source into ~/opt/openEMS (for Linux distributions without an openems
# package, e.g. Ubuntu 24.04). NEC Next finds ~/opt/openEMS/bin/openEMS automatically.
# Tested on Ubuntu 24.04 (x86_64). Needs about 1.5 GB of disk and 10-20 minutes.
set -e
PREFIX="${1:-$HOME/opt/openEMS}"
SRC="${OPENEMS_SRC:-$HOME/opt/openEMS-src}"
if command -v apt >/dev/null 2>&1; then
  sudo apt update
  sudo apt install -y build-essential cmake git libhdf5-dev libvtk9-dev libcgal-dev \
       libtinyxml-dev libexpat1-dev zlib1g-dev libboost-thread-dev libboost-system-dev \
       libboost-date-time-dev libboost-serialization-dev libboost-chrono-dev \
       libboost-program-options-dev python3-h5py
else
  echo "Install CMake, a C++ compiler, git and the HDF5, VTK, CGAL, TinyXML, expat, zlib and Boost"
  echo "development packages with your package manager, then run this script again."
  command -v cmake >/dev/null 2>&1 || exit 1
fi
if [ -d "$SRC/.git" ]; then
  git -C "$SRC" pull --recurse-submodules
else
  git clone --recursive https://github.com/thliebig/openEMS-Project.git "$SRC"
fi
mkdir -p "$SRC/build"
cd "$SRC/build"
cmake .. -DCMAKE_INSTALL_PREFIX="$PREFIX" -DBUILD_APPCSXCAD=NO -DCMAKE_BUILD_TYPE=Release
make -j"$(nproc)"
echo
echo "openEMS is installed in $PREFIX."
"$PREFIX/bin/openEMS" --help 2>&1 | head -3 || true
echo "In NEC Next: Tools > Settings > openEMS > Test, then tick Advanced mode."
