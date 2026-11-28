"""Panel for openEMS ("solid") designs: parameters, layers, metal, ports and run settings.

Every table edits the design dict in place and emits ``designChanged``; the
main window then redraws the geometry and refreshes the run estimate.  Cells
take the same expressions as the wire builder (variables, ``1.6mm``...).
"""
from __future__ import annotations

import json
from typing import Callable, List, Optional, Sequence, Tuple

from ..ems import mesh as meshmod
from ..ems.model import MESH_LEVELS, SUBSTRATES, ModelError, evaluate_design, parameterize
from . import theme
from .compat import Qt, QtCore, QtWidgets, Signal
from .compat import exec_ as _exec

# (key, header, width) per table; "points" is a list of [x, y] shown as "x,y; x,y"
LAYER_COLS = [("name", "Name", 110), ("thickness", "Thickness (mm)", 90), ("eps_r", "εr", 60),
              ("tan_d", "tan δ", 60)]
METAL_COLS = [("name", "Name", 100), ("level", "Level", 44), ("shape", "Shape", 64), ("x", "x", 60),
              ("y", "y", 60), ("w", "w (rect)", 60), ("l", "l (rect)", 60), ("anchor", "Anchor", 50), ("width", "Width (track)", 70),
              ("points", "Points (x,y; …)", 200)]
PORT_COLS = [("name", "Name", 80), ("dir", "Dir", 36), ("x", "x", 60), ("y", "y", 60), ("from", "From", 40),
             ("to", "To", 40), ("level", "Level", 40), ("gap", "Gap", 50), ("R", "R (Ω)", 50),
             ("amplitude", "Amp", 44), ("phase", "Phase °", 50)]
VIA_COLS = [("x", "x", 60), ("y", "y", 60), ("from", "From", 44), ("to", "To", 44), ("diameter", "Ø", 50),
            ("z0", "z0 (opt.)", 60), ("z1", "z1 (opt.)", 60)]
DIEL_COLS = [("name", "Name", 90), ("shape", "Shape", 70), ("x", "x", 55), ("y", "y", 55), ("z", "z", 50),
             ("w", "w", 50), ("l", "l", 50), ("r", "r (cyl.)", 55), ("h", "h", 50), ("eps_r", "εr", 50),
             ("tan_d", "tan δ", 55)]

NEW_ROWS = {
    "layers": {"name": "FR-4", "thickness": "1.6", "eps_r": "4.3", "tan_d": "0.02"},
    "metals": {"name": "Metal", "level": "1", "shape": "rect", "x": "0", "y": "0", "w": "10", "l": "10"},
    "ports": {"name": "Port", "dir": "z", "x": "0", "y": "0", "from": "0", "to": "1", "R": "50"},
    "vias": {"x": "0", "y": "0", "from": "0", "to": "1", "diameter": "0.6"},
    "dielectrics": {"name": "Block", "shape": "box", "x": "0", "y": "0", "z": "0", "w": "10", "l": "10",
                    "h": "5", "eps_r": "10", "tan_d": "0.001"},
}


def _pts_to_text(pts) -> str:
    return "; ".join(f"{p[0]},{p[1]}" for p in (pts or []))


def _text_to_pts(t: str):
    out = []
    for part in t.split(";"):
        part = part.strip()
        if not part:
            continue
        xy = [v.strip() for v in part.split(",")]
        if len(xy) != 2:
            raise ValueError(f"'{part}' is not an x,y pair")
        out.append(xy)
    return out


class RowTable(QtWidgets.QWidget):
    """Editable table over a list of dicts."""
    changed = Signal()

    def __init__(self, cols, new_row: dict, parent=None):
        super().__init__(parent)
        self.cols = cols
        self.new_row = new_row
        self.rows: List[dict] = []
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.table = QtWidgets.QTableWidget(0, len(cols))
        self.table.setHorizontalHeaderLabels([c[1] for c in cols])
        for i, c in enumerate(cols):
            self.table.setColumnWidth(i, c[2])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.itemChanged.connect(self._edited)
        lay.addWidget(self.table, 1)
        bar = QtWidgets.QHBoxLayout()
        self.b_add = QtWidgets.QPushButton("Add")
        self.b_dup = QtWidgets.QPushButton("Duplicate")
        self.b_del = QtWidgets.QPushButton("Remove")
        for b in (self.b_add, self.b_dup, self.b_del):
            bar.addWidget(b)
        bar.addStretch(1)
        self.extra_bar = bar
        lay.addLayout(bar)
        self.b_add.clicked.connect(lambda: self._add(dict(self.new_row)))
        self.b_dup.clicked.connect(self._dup)
        self.b_del.clicked.connect(self._del)

    def load(self, rows: List[dict]):
        self.rows = rows
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, (key, _h, _w) in enumerate(self.cols):
                v = row.get(key, "")
                txt = _pts_to_text(v) if key == "points" else ("" if v is None else str(v))
                self.table.setItem(r, c, QtWidgets.QTableWidgetItem(txt))
        self.table.blockSignals(False)

    def _edited(self, item):
        r, c = item.row(), item.column()
        if r >= len(self.rows):
            return
        key = self.cols[c][0]
        txt = item.text().strip()
        row = self.rows[r]
        try:
            if key == "points":
                row[key] = _text_to_pts(txt)
            elif txt == "":
                row.pop(key, None)
            elif key in ("level", "from", "to"):
                row[key] = int(txt)
            else:
                row[key] = txt
        except ValueError as e:
            item.setToolTip(str(e))
            item.setForeground(Qt.GlobalColor.red)
            return
        item.setToolTip("")
        item.setData(Qt.ItemDataRole.ForegroundRole, None)
        self.changed.emit()

    def _add(self, row):
        self.rows.append(row)
        self.load(self.rows)
        self.table.selectRow(len(self.rows) - 1)
        self.changed.emit()

    def _dup(self):
        r = self.table.currentRow()
        if 0 <= r < len(self.rows):
            self._add(json.loads(json.dumps(self.rows[r])))

    def _del(self):
        r = self.table.currentRow()
        if 0 <= r < len(self.rows):
            del self.rows[r]
            self.load(self.rows)
            self.changed.emit()


class SolidPanel(QtWidgets.QWidget):
    designChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.design: Optional[dict] = None
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        head = QtWidgets.QHBoxLayout()
        head.setContentsMargins(6, 6, 6, 0)
        self.name = QtWidgets.QLineEdit()
        self.name.setPlaceholderText("Design name")
        self.name.editingFinished.connect(self._name_changed)
        badge = QtWidgets.QLabel("openEMS")
        badge.setObjectName("muted")
        head.addWidget(self.name, 1)
        head.addWidget(badge)
        lay.addLayout(head)
        self.tabs = QtWidgets.QTabWidget()
        lay.addWidget(self.tabs, 1)

        # parameters (variables)
        pw = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(pw)
        pl.setContentsMargins(0, 0, 0, 0)
        self.vars = QtWidgets.QTableWidget(0, 3)
        self.vars.setHorizontalHeaderLabels(["Name", "Expression", "Value"])
        self.vars.horizontalHeader().setStretchLastSection(True)
        self.vars.setColumnWidth(0, 90)
        self.vars.setColumnWidth(1, 160)
        self.vars.itemChanged.connect(self._var_edited)
        pl.addWidget(self.vars, 1)
        vb = QtWidgets.QHBoxLayout()
        b_add = QtWidgets.QPushButton("Add parameter")
        b_del = QtWidgets.QPushButton("Remove")
        b_add.clicked.connect(self._var_add)
        b_del.clicked.connect(self._var_del)
        vb.addWidget(b_add)
        vb.addWidget(b_del)
        vb.addStretch(1)
        pl.addLayout(vb)
        hint = QtWidgets.QLabel("Lengths are in mm (a suffix such as 0.5in converts). Every cell in the other "
                                "tabs can use these parameters.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        pl.addWidget(hint)
        self.tabs.addTab(pw, "Parameters")

        # board + layers
        lw = QtWidgets.QWidget()
        ll = QtWidgets.QVBoxLayout(lw)
        ll.setContentsMargins(0, 0, 0, 0)
        form = QtWidgets.QHBoxLayout()
        self.board_w = QtWidgets.QLineEdit()
        self.board_l = QtWidgets.QLineEdit()
        for w in (self.board_w, self.board_l):
            w.editingFinished.connect(self._board_changed)
        form.addWidget(QtWidgets.QLabel("Board width"))
        form.addWidget(self.board_w)
        form.addWidget(QtWidgets.QLabel("length"))
        form.addWidget(self.board_l)
        ll.addLayout(form)
        self.layers = RowTable(LAYER_COLS, NEW_ROWS["layers"])
        self.preset = QtWidgets.QComboBox()
        self.preset.addItem("Apply substrate preset…")
        self.preset.addItems(list(SUBSTRATES))
        self.preset.activated.connect(self._apply_preset)
        self.layers.extra_bar.addWidget(self.preset)
        ll.addWidget(self.layers, 1)
        lh = QtWidgets.QLabel("Layer 1 sits on z = 0. Copper level 0 is its bottom face, level 1 its top, "
                              "level 2 the top of layer 2, and so on.")
        lh.setObjectName("muted")
        lh.setWordWrap(True)
        ll.addWidget(lh)
        self.tabs.addTab(lw, "Board")

        self.metals = RowTable(METAL_COLS, NEW_ROWS["metals"])
        self.tabs.addTab(self._with_hint(self.metals, "Shape is rect (x, y = centre, or the side or corner named in Anchor: "
                                         "w, e, s, n, sw, se, nw, ne; w, l), polygon (Points) or track (Points "
                                         "and Width). Metal is a zero-thickness perfect conductor. Make parameter "
                                         "turns a length into a tunable parameter."), "Metal")
        self.ports = RowTable(PORT_COLS, NEW_ROWS["ports"])
        self.tabs.addTab(self._with_hint(self.ports, "Dir z joins copper level From to level To at (x, y). "
                                         "Dir x or y is a gap port of width Gap on copper Level, centred on (x, y). "
                                         "Amp and Phase drive several ports together (arrays); a larger phase leads, "
                                         "and the phase is exact at the centre of the sweep."), "Ports")
        self.vias = RowTable(VIA_COLS, NEW_ROWS["vias"])
        self.tabs.addTab(self.vias, "Vias")
        self.diel = RowTable(DIEL_COLS, NEW_ROWS["dielectrics"])
        self.tabs.addTab(self._with_hint(self.diel, "Dielectric blocks: shape box (w, l, h) or cylinder (r, h), "
                                         "bottom at z."), "Dielectrics")
        for t in (self.layers, self.metals, self.ports, self.vias, self.diel):
            t.changed.connect(self._changed)
        b_par = QtWidgets.QPushButton("Make parameter…")
        b_par.setToolTip("Turn the selected rectangle's length into a parameter you can tune, "
                         "keeping one end where it is")
        b_par.clicked.connect(self._make_parameter)
        self.metals.extra_bar.insertWidget(3, b_par)

        # run settings
        sw = QtWidgets.QWidget()
        sf = QtWidgets.QFormLayout(sw)
        self.mesh_q = QtWidgets.QComboBox()
        self.mesh_q.addItems([f"{k} ({v} cells per wavelength)" for k, v in MESH_LEVELS.items()])
        self.bc = QtWidgets.QComboBox()
        self.bc.addItems(["MUR (fast)", "PML (more accurate, slower)"])
        self.end_db = QtWidgets.QSpinBox()
        self.end_db.setRange(-80, -10)
        self.end_db.setSuffix(" dB")
        self.max_steps = QtWidgets.QSpinBox()
        self.max_steps.setRange(1000, 2_000_000)
        self.max_steps.setSingleStep(10000)
        sf.addRow("Mesh", self.mesh_q)
        sf.addRow("Boundary", self.bc)
        sf.addRow("Stop when energy falls to", self.end_db)
        sf.addRow("Step limit", self.max_steps)
        self.estimate = QtWidgets.QLabel("")
        self.estimate.setWordWrap(True)
        sf.addRow(self.estimate)
        self.mesh_q.currentIndexChanged.connect(lambda _: self._sim_changed())
        self.bc.currentIndexChanged.connect(lambda _: self._sim_changed())
        self.end_db.valueChanged.connect(lambda _: self._sim_changed())
        self.max_steps.valueChanged.connect(lambda _: self._sim_changed())
        self.tabs.addTab(sw, "openEMS")

        # raw JSON
        jw = QtWidgets.QWidget()
        jl = QtWidgets.QVBoxLayout(jw)
        jl.setContentsMargins(0, 0, 0, 0)
        self.json = QtWidgets.QPlainTextEdit()
        self.json.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
        jl.addWidget(self.json, 1)
        jb = QtWidgets.QPushButton("Apply JSON")
        jb.clicked.connect(self._apply_json)
        jl.addWidget(jb, 0, Qt.AlignmentFlag.AlignRight)
        self.tabs.addTab(jw, "JSON")
        self.tabs.currentChanged.connect(self._tab_changed)

    @staticmethod
    def _with_hint(w, text):
        box = QtWidgets.QWidget()
        l = QtWidgets.QVBoxLayout(box)
        l.setContentsMargins(0, 0, 0, 0)
        l.addWidget(w, 1)
        h = QtWidgets.QLabel(text)
        h.setObjectName("muted")
        h.setWordWrap(True)
        l.addWidget(h)
        return box

    # -- loading -------------------------------------------------------------
    def set_design(self, d: dict):
        self.design = d
        for k in ("layers", "metals", "ports", "vias", "dielectrics"):
            d.setdefault(k, [])
        d.setdefault("variables", {})
        d.setdefault("board", {"width": "60", "length": "60"})
        d.setdefault("sim", {})
        self.name.setText(d.get("name", ""))
        self.board_w.setText(str(d["board"].get("width", "")))
        self.board_l.setText(str(d["board"].get("length", "")))
        self.layers.load(d["layers"])
        self.metals.load(d["metals"])
        self.ports.load(d["ports"])
        self.vias.load(d["vias"])
        self.diel.load(d["dielectrics"])
        self._load_vars()
        sim = d["sim"]
        for w in (self.mesh_q, self.bc, self.end_db, self.max_steps):
            w.blockSignals(True)
        self.mesh_q.setCurrentIndex(max(0, list(MESH_LEVELS).index(sim.get("mesh", "normal"))
                                        if sim.get("mesh", "normal") in MESH_LEVELS else 1))
        self.bc.setCurrentIndex(1 if str(sim.get("boundary", "MUR")).upper() == "PML" else 0)
        self.end_db.setValue(int(float(sim.get("end_db", -40))))
        self.max_steps.setValue(int(float(sim.get("max_steps", 60000))))
        for w in (self.mesh_q, self.bc, self.end_db, self.max_steps):
            w.blockSignals(False)
        self.refresh()

    def _load_vars(self):
        vs = self.design.get("variables") or {}
        self.vars.blockSignals(True)
        self.vars.setRowCount(len(vs))
        try:
            syms = evaluate_design(self.design).symbols
        except ModelError:
            syms = {}
        for r, (k, v) in enumerate(vs.items()):
            self.vars.setItem(r, 0, QtWidgets.QTableWidgetItem(k))
            self.vars.setItem(r, 1, QtWidgets.QTableWidgetItem(str(v)))
            val = QtWidgets.QTableWidgetItem(f"{syms[k]:.6g}" if k in syms else "")
            val.setFlags(val.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.vars.setItem(r, 2, val)
        self.vars.blockSignals(False)

    # -- edits ---------------------------------------------------------------
    def _changed(self):
        self._load_vars()
        self.designChanged.emit()

    def _name_changed(self):
        if self.design is not None and self.name.text().strip() != self.design.get("name"):
            self.design["name"] = self.name.text().strip()
            self.designChanged.emit()

    def _board_changed(self):
        if self.design is None:
            return
        self.design.setdefault("board", {}).update({"width": self.board_w.text().strip(),
                                                    "length": self.board_l.text().strip()})
        self._changed()

    def _apply_preset(self, idx):
        if idx <= 0 or self.design is None:
            return
        name = self.preset.itemText(idx)
        er, td = SUBSTRATES[name]
        r = self.layers.table.currentRow()
        rows = self.design["layers"]
        if not rows:
            rows.append(dict(NEW_ROWS["layers"]))
            r = 0
        r = r if 0 <= r < len(rows) else 0
        rows[r].update({"name": name, "eps_r": f"{er:g}", "tan_d": f"{td:g}"})
        self.layers.load(rows)
        self.preset.setCurrentIndex(0)
        self._changed()

    def _var_edited(self, item):
        if self.design is None:
            return
        items = []
        for r in range(self.vars.rowCount()):
            k = self.vars.item(r, 0)
            v = self.vars.item(r, 1)
            if k and k.text().strip():
                items.append((k.text().strip(), v.text().strip() if v else "0"))
        self.design["variables"] = dict(items)
        self._changed()

    def _make_parameter(self):
        r = self.metals.table.currentRow()
        rows = self.design.get("metals") if self.design else None
        if not rows or not 0 <= r < len(rows):
            QtWidgets.QMessageBox.information(self, "Make parameter", "Select a metal row first.")
            return
        m = rows[r]
        if m.get("shape", "rect") != "rect":
            QtWidgets.QMessageBox.information(
                self, "Make parameter", "Only rectangles can be parameterized. Imported straight tracks and "
                "rectangular pads are rectangles; for a polygon, redraw it as rectangles or a track.")
            return
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(f"Make parameter: {m.get('name', '')}")
        f = QtWidgets.QFormLayout(dlg)
        which = QtWidgets.QComboBox()
        which.addItems(["Length along x (w)", "Length along y (l)"])
        keep = QtWidgets.QComboBox()
        name = QtWidgets.QLineEdit()

        def fill():
            keep.clear()
            if which.currentIndex() == 0:
                keep.addItems(["West (left) end", "East (right) end", "Centre"])
            else:
                keep.addItems(["South (bottom) end", "North (top) end", "Centre"])
            base = "".join(ch for ch in (m.get("name") or "p").title() if ch.isalnum())[:10] or "p"
            n, cand = 1, f"{base}_{'w' if which.currentIndex() == 0 else 'l'}"
            while cand in (self.design.get("variables") or {}):
                n += 1
                cand = f"{base}_{'w' if which.currentIndex() == 0 else 'l'}{n}"
            name.setText(cand)
        which.currentIndexChanged.connect(fill)
        fill()
        f.addRow("Length", which)
        f.addRow("Keep fixed", keep)
        f.addRow("Parameter name", name)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                        QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        f.addRow(bb)
        if not _exec(dlg):
            return
        field_ = "w" if which.currentIndex() == 0 else "l"
        k = (("w", "e", "c") if field_ == "w" else ("s", "n", "c"))[keep.currentIndex()]
        try:
            parameterize(self.design, r, field_, k, name.text().strip())
        except ModelError as e:
            QtWidgets.QMessageBox.warning(self, "Make parameter", str(e))
            return
        self.metals.load(rows)
        self.tabs.setCurrentIndex(0)
        self._changed()

    def _var_add(self):
        vs = self.design.setdefault("variables", {})
        n = 1
        while f"p{n}" in vs:
            n += 1
        vs[f"p{n}"] = "1"
        self._changed()

    def _var_del(self):
        r = self.vars.currentRow()
        vs = self.design.get("variables") or {}
        if 0 <= r < len(vs):
            del vs[list(vs)[r]]
            self._changed()

    def _sim_changed(self):
        if self.design is None:
            return
        sim = self.design.setdefault("sim", {})
        sim["mesh"] = list(MESH_LEVELS)[self.mesh_q.currentIndex()]
        sim["boundary"] = "PML" if self.bc.currentIndex() == 1 else "MUR"
        sim["end_db"] = str(self.end_db.value())
        sim["max_steps"] = str(self.max_steps.value())
        self.designChanged.emit()

    def _tab_changed(self, i):
        if self.tabs.tabText(i) == "JSON" and self.design is not None:
            self.json.setPlainText(json.dumps(self.design, indent=1))

    def _apply_json(self):
        try:
            d = json.loads(self.json.toPlainText())
            if d.get("kind") != "solid":
                raise ValueError('"kind" must be "solid"')
        except ValueError as e:
            QtWidgets.QMessageBox.warning(self, "JSON", str(e))
            return
        self.design.clear()
        self.design.update(d)
        self.set_design(self.design)
        self.designChanged.emit()

    # -- estimate ------------------------------------------------------------
    def refresh(self, speed_mcells: float = 60.0) -> Tuple[Optional[dict], str]:
        """Update the run estimate; returns (estimate, error)."""
        if self.design is None:
            return None, ""
        try:
            s = evaluate_design(self.design)
            m = meshmod.build(s)
            est = meshmod.estimate(s, m)
        except ModelError as e:
            self.estimate.setText(f"<span style='color:{theme.BAD}'>{e}</span>")
            return None, str(e)
        secs = est["cells"] * est["steps"] / (speed_mcells * 1e6)
        t = f"{secs:.0f} s" if secs < 90 else f"{secs / 60:.0f} min"
        warn = ""
        if est["memory_mb"] > 2000 or est["cells"] > 20e6:
            warn = (f"<br><span style='color:{theme.BAD}'>Very large model: it may not fit in memory, "
                    "especially on a Raspberry Pi. Use a coarser mesh or a smaller region.</span>")
        elif est["memory_mb"] > 500:
            warn = (f"<br><span style='color:{theme.WARN}'>Large model: expect a long run on a Raspberry Pi."
                    "</span>")
        lx, ly, lz = est["lines"]
        self.estimate.setText(
            f"<b>Estimate</b>: {est['cells']:,} cells ({lx}×{ly}×{lz}), about {est['memory_mb']:.0f} MB, "
            f"up to {est['steps']:,} steps, roughly {t} on a desktop PC (far longer on a Pi).{warn}")
        return est, ""
