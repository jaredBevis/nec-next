# openEMS engine: validation checklist

Things to check on real hardware before merging. Everything below already passes in a Linux container (63 tests, openEMS v0.0.36 built from source, headless GUI); none of it has been run on Windows, a Raspberry Pi or a physical antenna.

## 1. NEC2c still the default (every platform)

- [ ] Open NEC Next with advanced mode off. Open a few `.nnx` and `.nec` examples, run sweep and pattern. Results and speed should match 0.3.0.
- [ ] *Tools ▸ Settings*: the Advanced mode box is greyed out until an openEMS folder passes **Test**.
- [ ] *File ▸ New openEMS design…* and *File ▸ Import KiCad PCB…* ask to open Settings while advanced mode is off.

## 2. Installs (follow docs/INSTALL_OPENEMS.md word for word)

- [ ] **Windows 10/11**: unzip the openEMS release, run `install_windows.bat` (h5py comes in through requirements.txt), point Settings at the openEMS folder, press **Test**. Expect the version, "h5py found", and no untested-version warning for v0.0.36.
- [ ] **Debian 12/13 or Ubuntu with an `openems` apt package**: `./install_linux.sh --advanced`, then Settings ▸ Test with the folder left empty (found on PATH).
- [ ] **Ubuntu 24.04 (no apt package)**: `./build_openems_linux.sh`, then point Settings at `~/opt/openEMS`. Note the build time.
- [ ] **Raspberry Pi OS 64-bit (Pi 4/5)**: `./build_openems_linux.sh`. Note build time and memory; check the swap advice in the guide is enough on a 4 GB Pi.
- [ ] On each: *Help ▸ Installing openEMS* opens the guide.
- [ ] Remove or rename the openEMS folder and restart: advanced mode should turn itself off with a clear message, not crash.

## 3. Reference antennas (container results to compare against)

Run each example from *File ▸ Examples ▸ openEMS designs* on the **normal** mesh and note the run time per platform.

| Example | Container result (normal mesh) |
|---|---|
| Probe-fed patch (FR-4) | S11 min 2401 MHz, −19 dB |
| Inset-fed patch | 2483 MHz, −16 dB |
| Slot dipole | 2591 MHz, −15 dB |
| Printed inverted-F | 2452 MHz, −18 dB, about 91% efficiency |
| Dielectric resonator | 4970 MHz, −14 dB |
| Strip dipole | S11 min 2311 MHz (NEC2c gives about 2410 MHz for the same strip; compare the X = 0 crossing too) |
| Two-patch array, dphi 0 / 90 | broadside / beam 20° off zenith towards −y, coupling −24 dB |

- [ ] Same numbers within about 1% on Windows and the Pi.
- [ ] Pi run times are acceptable on the coarse mesh (container: 4 to 10 s per run).
- [ ] If you have a VNA: build the probe-fed patch or the inverted-F and compare the measured S11 dip with the simulation. Expect FR-4 εr spread to move it a few percent.

## 3b. Editing openEMS designs

- [ ] Open the probe-fed patch. Click the patch, the ground, the substrate edge and the feed in the 3D view: each selects its row on the Structure tab and turns white/bright in 3D. Selecting rows in the list highlights them in 3D.
- [ ] Insert a rectangle, track, polygon, port, via, layer and dielectric with the quick buttons; edit fields in the form (expressions such as `W/2` or `0.5in` show their value); Duplicate (Ctrl+D) and Delete. The 3D view follows every edit.
- [ ] Press Run: the button shows ⏳ Running… until the run finishes, fails or is stopped. The copper and ground render solid with no flicker while panning (GL view).

## 4. KiCad import

- [ ] Import `tests/data/ifa_board.kicad_pcb` with crop x 85–115, y 80–120 and the gap port TP1.1–TP1.2. Expect a single 1.6 mm layer, 5 metals, 5 vias, and S11 min near 2357 MHz on the coarse mesh.
- [ ] Import one of your own RF boards (KiCad 7 or 8, zones refilled before saving). Draw the crop round the antenna and a reasonable slice of ground. Check in the 3D view that tracks, pads, zone holes and vias landed where KiCad shows them (y is flipped: up in NEC Next is up on screen in KiCad).
- [ ] Try both feed types on that board: across a 0 Ω/matching footprint gap, and pad to ground below. Confirm the port sits where you expect.
- [ ] A 4- or 6-layer board: inner layers with no copper in the crop should be dropped (the import message says which), and the run should not crawl because of thin prepregs.
- [ ] Antenna footprints that draw copper with fp_poly/fp_line (not pads) come through.
- [ ] Large board, small crop: the import should take seconds, not minutes.

## 5. Tuning

- [ ] On an imported antenna, click the radiator rectangle in the 3D view (or on the Structure tab) ▸ **Make parameter…** (keep the fed end fixed). The geometry should not move.
- [ ] *Tools ▸ Tune variable*: tune to your target. Container: 2357 → 2451 MHz in three runs. **Use selected value** applies it.
- [ ] Re-run the tuned value on the normal mesh and compare.

## 6. NEC2c tuning and optimizing

- [ ] Open *03 Yagi 3-element 20m*, *Tools ▸ Optimize*: tick refl, de, dir, s1, s2; goals SWR ≤ 1.5 over 14.0–14.35, gain ≥ 12.5 dBi and F/B ≥ 20 dB at 14.175 over average ground. Container: 150 runs, SWR and F/B met, gain 12.47 dBi. **Use best values** and check the design re-runs with those numbers.
- [ ] A multiband antenna of your own (fan dipole, trap dipole, EFHW): one SWR goal per band.
- [ ] *Tools ▸ Tune variable* on a raw `.nec` deck with SY variables: the SY line is rewritten, the rest of the deck untouched.
- [ ] Compare a result with 4NEC2's optimizer on the same model if you have one handy.

## 7. Arrays

- [ ] Two-patch array: change `dphi` to 90 and −90; the beam should swing to opposite sides. **Show port** switches the tiles between the two active impedances.
- [ ] *Tools ▸ Port coupling*: S12 = S21, Touchstone `.s2p` opens in your VNA or RF tool of choice.

## Defaults chosen while you were away

- MUR boundary, normal mesh (λ/20), −40 dB end criterion, 60,000 step limit. KiCad imports default to the coarse mesh.
- Vias are written as a PEC box round a mesh line through the via centre (a thin cylinder could miss the mesh entirely).
- Imported KiCad tracks keep their round ends as square ends half a track width past each end point.
- A port's phase is a time delay, exact at the sweep centre; a larger phase leads.
- Optimizer cost: weighted squared shortfall (SWR excess over target as a fraction, 3 dB of gain or F/B shortfall counting like SWR at twice its target). It is 0 once every goal is met, so it stops there rather than keep improving; set targets as ambitious as you want.
- Not done yet: writing tuned values back into the KiCad board, far-field superposition from per-port runs.
