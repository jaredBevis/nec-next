"""openEMS (FDTD) support: solid / planar designs, meshing, model files and results.

NEC Next does not import openEMS's Python bindings.  It writes the CSXCAD XML
model itself and runs the ``openEMS`` and ``nf2ff`` programs from the folder
set in Settings (the way FreeCAD runs ElmerSolver), then reads the plain-text
port probes and the HDF5 far-field file.
"""
