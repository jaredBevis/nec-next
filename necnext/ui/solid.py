"""Panel for openEMS ("solid") designs.

The Structure tab works like the wire builder: a list of everything in the
design (board and layers, copper, ports, vias, dielectric blocks), quick insert
buttons, and a property form for the selected item.  The list and the 3D view
select each other.  Every edit changes the design dict in place and emits
``designChanged``; fields take the same expressions as the wire builder
(parameters, ``1.6mm``...).
"""
from __future__ import annotations

import copy
import json
from typing import Optional, Tuple

from ..ems import mesh as meshmod
from ..deck import evaluate
from ..ems.model import (ANCHORS, MESH_LEVELS, SUBSTRATES, ModelError, _mm_expr, _symbols, evaluate_design,
                         parameterize)
from . import theme
from .compat import FlowLayout, QShortcut, Qt, QtCore, QtGui, QtWidgets, Signal
from .compat import exec_ as _exec

NEW_ROWS = {
    "layers": {"name": "FR-4", "thickness": "1.6", "eps_r": "4.3", "tan_d": "0.02"},
    "metals": {"name": "Metal", "level": 1, "shape": "rect", "x": "0", "y": "0", "w": "10", "l": "10"},
    "ports": {"name": "Port", "dir": "z", "x": "0", "y": "0", "from": 0, "to": 1, "R": "50"},
    "vias": {"x": "0", "y": "0", "from": 0, "to": 1, "diameter": "0.6"},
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




ROLE = Qt.ItemDataRole.UserRole
ICONS = {"board": "◆", "layers": "▤", "metals": "▭", "ports": "⚡", "vias": "●", "dielectrics": "▣"}
GROUPS = (("metals", "Copper"), ("ports", "Ports"), ("vias", "Vias"), ("dielectrics", "Dielectric blocks"))
SHAPE_ICONS = {"rect": "▭", "polygon": "⬠", "track": "━"}
ANCHOR_NAMES = {"c": "Centre", "w": "West side (left)", "e": "East side (right)", "s": "South side (bottom)",
                "n": "North side (top)", "sw": "South-west corner", "se": "South-east corner",
                "nw": "North-west corner", "ne": "North-east corner"}


def _f(v) -> str:
    return "" if v is None else str(v)


class SolidPanel(QtWidgets.QWidget):
    designChanged = Signal()
    selectionChanged = Signal(object)    # (design list, row) or None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.design: Optional[dict] = None
        self._sel: Tuple = ("board",)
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

        # ---- structure: quick insert, list, property form
        sw_ = QtWidgets.QWidget()
        sl = QtWidgets.QVBoxLayout(sw_)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(0)
        strip = QtWidgets.QWidget()
        quick = FlowLayout(strip, 0, 4, 4)
        quick.setContentsMargins(6, 6, 6, 4)

        def qb(text, tip, fn, primary=False):
            b = QtWidgets.QToolButton() if not primary else QtWidgets.QPushButton()
            b.setText(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            if primary:
                b.setObjectName("primary")
            quick.addWidget(b)
            return b
        qb("▭ Rectangle", "Add a copper rectangle (patch, pad, strip or ground)", lambda: self.add("metals", "rect"))
        qb("━ Track", "Add a copper track (centre line points and a width)", lambda: self.add("metals", "track"))
        qb("⬠ Polygon", "Add a copper polygon", lambda: self.add("metals", "polygon"))
        qb("⚡ Port", "Add a feed port", lambda: self.add("ports"))
        qb("● Via", "Add a via between two copper levels", lambda: self.add("vias"))
        qb("▤ Layer", "Add a substrate layer on top of the stack", lambda: self.add("layers"))
        qb("▣ Dielectric", "Add a dielectric block (box or cylinder)", lambda: self.add("dielectrics"))
        self.b_dup = QtWidgets.QPushButton("Duplicate")
        self.b_rm = QtWidgets.QPushButton("Delete")
        self.b_par = QtWidgets.QPushButton("Make parameter…")
        self.b_par.setToolTip("Turn the selected rectangle's length into a parameter you can tune, "
                              "keeping one end where it is")
        for b in (self.b_dup, self.b_rm, self.b_par):
            quick.addWidget(b)
        self.b_dup.clicked.connect(self.duplicate)
        self.b_rm.clicked.connect(self.delete)
        self.b_par.clicked.connect(self._make_parameter)
        sl.addWidget(strip)
        split = QtWidgets.QSplitter(Qt.Orientation.Vertical)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(["Item", "Details"])
        self.tree.setUniformRowHeights(True)
        self.tree.setColumnWidth(0, 190)
        self.tree.itemSelectionChanged.connect(self._on_select)
        split.addWidget(self.tree)
        self.form_area = QtWidgets.QScrollArea()
        self.form_area.setWidgetResizable(True)
        self.form_area.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        split.addWidget(self.form_area)
        split.setSizes([300, 320])
        split.setChildrenCollapsible(False)
        self.tree.setMinimumHeight(110)
        self.form_area.setMinimumHeight(90)
        sl.addWidget(split, 1)
        self.msg = QtWidgets.QLabel("")
        self.msg.setWordWrap(True)
        self.msg.setObjectName("muted")
        self.msg.setContentsMargins(8, 4, 8, 4)
        sl.addWidget(self.msg)
        for key, fn in (("Delete", self.delete), ("Ctrl+D", self.duplicate)):
            sc = QShortcut(QtGui.QKeySequence(key), self.tree)
            sc.activated.connect(fn)
        self.tabs.addTab(sw_, "Structure")

        # ---- parameters (variables)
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
        hint = QtWidgets.QLabel("Lengths are in mm (a suffix such as 0.5in converts). Every field on the "
                                "Structure tab can use these parameters.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        pl.addWidget(hint)
        self.tabs.addTab(pw, "Parameters")

        # ---- run settings
        rw = QtWidgets.QWidget()
        sf = QtWidgets.QFormLayout(rw)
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
        self.tabs.addTab(rw, "openEMS")

        # ---- raw JSON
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

    # -- loading -------------------------------------------------------------
    def set_design(self, d: dict):
        self.design = d
        for k in ("layers", "metals", "ports", "vias", "dielectrics"):
            d.setdefault(k, [])
        d.setdefault("variables", {})
        d.setdefault("board", {"width": "60", "length": "60"})
        d.setdefault("sim", {})
        self.name.setText(d.get("name", ""))
        self._sel = ("board",)
        self.rebuild()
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

    # -- the structure list --------------------------------------------------
    def _syms(self):
        try:
            return _symbols(self.design or {})
        except ModelError:
            return {}

    def _num(self, v, syms):
        try:
            return evaluate(_mm_expr(v), syms)
        except Exception:  # noqa: BLE001
            return None

    def _levels(self):
        """[(level, label)] for the copper level combos."""
        layers = (self.design or {}).get("layers") or []
        out = [(0, "0: bottom of " + (layers[0].get("name") or "layer 1") if layers else "0: z = 0")]
        for i, l in enumerate(layers):
            out.append((i + 1, f"{i + 1}: top of {l.get('name') or f'layer {i + 1}'}"))
        return out

    def _label(self, key, i):
        d = self.design
        row = d[key][i]
        syms = self._syms()

        def n(v, unit=""):
            x = self._num(v, syms) if v not in (None, "") else None
            return "?" if x is None else f"{x:.4g}{unit}"
        if key == "layers":
            return (f"{ICONS['layers']}  {row.get('name') or f'Layer {i + 1}'}",
                    f"{n(row.get('thickness'), ' mm')} · εr {n(row.get('eps_r'))}")
        if key == "metals":
            sh = row.get("shape", "rect")
            nm = f"{SHAPE_ICONS.get(sh, '▭')}  {row.get('name') or f'Metal {i + 1}'}"
            if sh == "rect":
                det = f"{n(row.get('w'))} × {n(row.get('l'))} mm at ({n(row.get('x'))}, {n(row.get('y'))})"
            elif sh == "track":
                det = f"track, {len(row.get('points') or [])} points, {n(row.get('width'), ' mm')} wide"
            else:
                det = f"polygon, {len(row.get('points') or [])} points"
            return nm, f"{det} · level {row.get('level', '')}"
        if key == "ports":
            dr = str(row.get("dir", "z")).lower()
            where = (f"levels {row.get('from', 0)}→{row.get('to', '')}" if dr == "z"
                     else f"gap {n(row.get('gap', 1), ' mm')} along {dr}, level {row.get('level', '')}")
            ph = row.get("phase")
            return (f"{ICONS['ports']}  {row.get('name') or f'Port {i + 1}'}",
                    f"({n(row.get('x'))}, {n(row.get('y'))}) · {where} · {n(row.get('R', 50), ' Ω')}"
                    + (f" · {ph}°" if ph not in (None, "", "0") else ""))
        if key == "vias":
            return (f"{ICONS['vias']}  Via {i + 1}",
                    f"({n(row.get('x'))}, {n(row.get('y'))}) Ø {n(row.get('diameter', 0.6))} · "
                    f"levels {row.get('from', 0)}→{row.get('to', '')}")
        sh = row.get("shape", "box")
        size = (f"{n(row.get('w'))} × {n(row.get('l'))}" if sh == "box" else f"r {n(row.get('r'))}")
        return (f"{ICONS['dielectrics']}  {row.get('name') or f'Block {i + 1}'}",
                f"{sh} {size} × h {n(row.get('h'))} · εr {n(row.get('eps_r'))}")

    def rebuild(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        d = self.design
        if not d:
            self.tree.blockSignals(False)
            return
        bold = self.tree.font()
        bold.setBold(True)
        root = QtWidgets.QTreeWidgetItem([f"{ICONS['board']}  Board and stackup", self._board_label()])
        root.setData(0, ROLE, ("board",))
        root.setFont(0, bold)
        self.tree.addTopLevelItem(root)
        target = root if self._sel == ("board",) else None
        for i in range(len(d["layers"])):
            c = QtWidgets.QTreeWidgetItem(list(self._label("layers", i)))
            c.setData(0, ROLE, ("layers", i))
            root.addChild(c)
            if self._sel == ("layers", i):
                target = c
        root.setExpanded(True)
        cols = {"ports": theme.BAD, "vias": theme.WARN}
        for key, title in GROUPS:
            g = QtWidgets.QTreeWidgetItem([title, f"{len(d[key])}"])
            g.setData(0, ROLE, ("group", key))
            g.setFont(0, bold)
            self.tree.addTopLevelItem(g)
            if self._sel == ("group", key):
                target = g
            for i in range(len(d[key])):
                c = QtWidgets.QTreeWidgetItem(list(self._label(key, i)))
                c.setData(0, ROLE, (key, i))
                if key in cols:
                    c.setForeground(0, QtGui.QBrush(QtGui.QColor(cols[key])))
                g.addChild(c)
                if self._sel == (key, i):
                    target = c
            g.setExpanded(True)
        self.tree.blockSignals(False)
        if target is None:
            target = root
            self._sel = ("board",)
        self.tree.setCurrentItem(target)
        self._build_form()
        self._update_buttons()

    def _board_label(self) -> str:
        b = self.design.get("board") or {}
        syms = self._syms()
        w, ln = (self._num(b.get(k, ""), syms) for k in ("width", "length"))
        size = f"{w:.4g} × {ln:.4g} mm" if w is not None and ln is not None else "size?"
        return f"{size}, {len(self.design['layers'])} layer(s)"

    def _refresh_labels(self):
        """Update list texts without rebuilding (keeps focus in the form)."""
        it = QtWidgets.QTreeWidgetItemIterator(self.tree)
        d = self.design
        while it.value():
            node = it.value()
            key = tuple(node.data(0, ROLE) or ())
            try:
                if len(key) == 2 and key[0] in ("layers", "metals", "ports", "vias", "dielectrics"):
                    a, b = self._label(*key)
                    node.setText(0, a)
                    node.setText(1, b)
                elif key == ("board",):
                    node.setText(1, self._board_label())
                elif len(key) == 2 and key[0] == "group":
                    node.setText(1, str(len(d[key[1]])))
            except (IndexError, KeyError):
                pass
            it += 1

    def _update_buttons(self):
        s = self._sel
        item = s[0] in ("layers", "metals", "ports", "vias", "dielectrics")
        self.b_dup.setEnabled(item)
        self.b_rm.setEnabled(item)
        self.b_par.setEnabled(s[0] == "metals" and self.design["metals"][s[1]].get("shape", "rect") == "rect")

    # -- selection -----------------------------------------------------------
    def _on_select(self):
        cur = self.tree.currentItem()
        key = cur.data(0, ROLE) if cur else None
        if not key:
            return
        self._sel = tuple(key)
        self._build_form()
        self._update_buttons()
        self.selectionChanged.emit(self.current_selection())

    def current_selection(self):
        s = self._sel
        return (s[0], s[1]) if len(s) == 2 and s[0] != "group" else None

    def select(self, key: str, row: int):
        """Select (design list, row), e.g. from a click in the 3D view."""
        self.tabs.setCurrentIndex(0)
        want = (key, row)
        it = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while it.value():
            if tuple(it.value().data(0, ROLE) or ()) == want:
                self.tree.setCurrentItem(it.value())
                self.tree.scrollToItem(it.value())
                return
            it += 1

    # -- add / duplicate / delete ----------------------------------------------
    def _top_level(self) -> int:
        return len(self.design.get("layers") or [])

    def add(self, key: str, shape: str = ""):
        if self.design is None:
            return
        row = copy.deepcopy(NEW_ROWS[key])
        top = self._top_level()
        n = len(self.design[key]) + 1
        if key == "metals":
            row["level"] = top
            row["name"] = {"rect": "Rectangle", "track": "Track", "polygon": "Polygon"}[shape] + f" {n}"
            row["shape"] = shape
            if shape == "track":
                for k in ("w", "l"):
                    row.pop(k)
                row.update(points=[["-10", "0"], ["10", "0"]], width="1")
            elif shape == "polygon":
                for k in ("x", "y", "w", "l"):
                    row.pop(k)
                row["points"] = [["-5", "-5"], ["5", "-5"], ["0", "5"]]
        elif key == "ports":
            row.update(name=f"Port {n}", to=max(top, 1))
        elif key == "vias":
            row["to"] = max(top, 1)
        elif key == "dielectrics":
            row.update(name=f"Block {n}", z=_f(self._stack_height()))
        self.design[key].append(row)
        self._sel = (key, len(self.design[key]) - 1)
        self._changed(rebuild=True)
        self.selectionChanged.emit(self.current_selection())

    def _stack_height(self):
        syms = self._syms()
        return round(sum(self._num(l.get("thickness"), syms) or 0 for l in self.design.get("layers") or []), 6)

    def duplicate(self):
        s = self._sel
        if len(s) != 2 or s[0] in ("group",):
            return
        rows = self.design[s[0]]
        r = copy.deepcopy(rows[s[1]])
        if r.get("name"):
            r["name"] = r["name"] + " copy"
        rows.insert(s[1] + 1, r)
        self._sel = (s[0], s[1] + 1)
        self._changed(rebuild=True)
        self.selectionChanged.emit(self.current_selection())

    def delete(self):
        s = self._sel
        if len(s) != 2 or s[0] in ("group",):
            return
        rows = self.design[s[0]]
        del rows[s[1]]
        if rows:
            self._sel = (s[0], min(s[1], len(rows) - 1))
        else:
            self._sel = ("board",) if s[0] == "layers" else ("group", s[0])
        self._changed(rebuild=True)
        self.selectionChanged.emit(self.current_selection())

    # -- property forms ------------------------------------------------------
    def _build_form(self):
        w = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(w)
        outer.setContentsMargins(10, 8, 10, 10)
        form = QtWidgets.QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)
        s = self._sel
        if not self.design:
            self.form_area.setWidget(w)
            return
        syms = self._syms()

        def head(text, sub=""):
            h = QtWidgets.QLabel(f"{text} <span style='color:{theme.MUTED};font-weight:400'>{sub}</span>")
            h.setObjectName("h1")
            outer.addWidget(h)

        def note(html):
            n = QtWidgets.QLabel(html)
            n.setWordWrap(True)
            n.setObjectName("muted")
            outer.addSpacing(4)
            outer.addWidget(n)

        def text_field(obj, key, label, tip="", placeholder="", optional=False, numeric=True):
            e = QtWidgets.QLineEdit(_f(obj.get(key, "")))
            e.setToolTip(tip)
            if placeholder:
                e.setPlaceholderText(placeholder)
            hint = QtWidgets.QLabel("")
            hint.setObjectName("muted")
            hint.setMaximumWidth(110)

            def upd():
                t = e.text().strip()
                if not t or not numeric:
                    hint.setText("")
                    e.setStyleSheet("")
                    return
                v = self._num(t, syms)
                if v is None:
                    hint.setText("error")
                    e.setStyleSheet(f"border-color:{theme.BAD}")
                    return
                try:
                    float(t)
                    hint.setText("")
                except ValueError:
                    hint.setText(f"= {v:.6g}")
                e.setStyleSheet("")

            def commit():
                t = e.text().strip()
                if _f(obj.get(key, "")) == t:
                    return
                if t == "" and optional:
                    obj.pop(key, None)
                else:
                    obj[key] = t
                self._edited()
                upd()
            e.editingFinished.connect(commit)
            e.textChanged.connect(lambda _=None: upd())
            upd()
            row = QtWidgets.QHBoxLayout()
            row.addWidget(e, 1)
            row.addWidget(hint)
            form.addRow(label, row)
            return e

        def points_field(obj, key, label):
            e = QtWidgets.QPlainTextEdit(_pts_to_text(obj.get(key)).replace("; ", ";\n"))
            e.setMaximumHeight(110)
            e.setToolTip("One x, y pair per line (mm; parameters allowed)")
            err = QtWidgets.QLabel("")
            err.setObjectName("muted")

            def commit():
                try:
                    pts = _text_to_pts(e.toPlainText().replace("\n", ";"))
                except ValueError as ex:
                    err.setText(f"<span style='color:{theme.BAD}'>{ex}</span>")
                    return
                err.setText("")
                if pts != obj.get(key):
                    obj[key] = pts
                    self._edited()
            b = QtWidgets.QPushButton("Apply points")
            b.clicked.connect(commit)
            col = QtWidgets.QVBoxLayout()
            col.addWidget(e)
            r = QtWidgets.QHBoxLayout()
            r.addWidget(err, 1)
            r.addWidget(b)
            col.addLayout(r)
            form.addRow(label, col)

        def combo(obj, key, label, options, default=None, rebuild_form=False, as_int=False):
            cb = QtWidgets.QComboBox()
            for k, v in options:
                cb.addItem(v, k)
            cur = obj.get(key, default)
            try:
                cur = int(cur) if as_int else cur
            except (TypeError, ValueError):
                pass
            i = cb.findData(cur)
            if i < 0:
                cb.addItem(str(cur), cur)
                i = cb.count() - 1
            cb.setCurrentIndex(i)

            def ch(_):
                obj[key] = cb.currentData()
                self._edited()
                if rebuild_form:
                    QtCore.QTimer.singleShot(0, self._build_form)
                    QtCore.QTimer.singleShot(0, self._update_buttons)
            cb.currentIndexChanged.connect(ch)
            form.addRow(label, cb)
            return cb

        def name_field(obj, label="Name"):
            text_field(obj, "name", label, numeric=False)

        levels = self._levels()
        top = self._top_level()
        d = self.design
        if s[0] == "board":
            b = d.setdefault("board", {})
            head("Board and stackup", "the substrate everything sits on")
            text_field(b, "width", "Width (x, mm)")
            text_field(b, "length", "Length (y, mm)")
            text_field(b, "x", "Centre x (mm)", placeholder="0", optional=True)
            text_field(b, "y", "Centre y (mm)", placeholder="0", optional=True)
            outer.addLayout(form)
            bt = QtWidgets.QPushButton("▤ Add a layer on top")
            bt.clicked.connect(lambda: self.add("layers"))
            outer.addWidget(bt, 0, Qt.AlignmentFlag.AlignLeft)
            note("Layer 1 sits on z = 0. Copper level 0 is its bottom face, level 1 its top, level 2 the top "
                 "of layer 2, and so on. A ground plane is a copper rectangle the size of the board on level 0. "
                 "Click anything in the 3D view to select it here.")
        elif s[0] == "layers":
            l = d["layers"][s[1]]
            head(l.get("name") or f"Layer {s[1] + 1}", f"layer {s[1] + 1} of {len(d['layers'])}, bottom to top")
            name_field(l)
            text_field(l, "thickness", "Thickness (mm)")
            text_field(l, "eps_r", "Permittivity εr")
            text_field(l, "tan_d", "Loss tangent tan δ")
            pr = QtWidgets.QComboBox()
            pr.addItem("Choose a material…")
            pr.addItems(list(SUBSTRATES))

            def preset(idx):
                if idx <= 0:
                    return
                nm = pr.itemText(idx)
                er, td = SUBSTRATES[nm]
                l.update({"name": nm, "eps_r": f"{er:g}", "tan_d": f"{td:g}"})
                self._edited()
                QtCore.QTimer.singleShot(0, self._build_form)
            pr.activated.connect(preset)
            form.addRow("Material preset", pr)
            outer.addLayout(form)
            note(f"Its bottom face is copper level {s[1]} and its top face level {s[1] + 1}.")
        elif s[0] == "group":
            key = s[1]
            title = dict(GROUPS)[key]
            head(title, f"{len(d[key])} item(s)")
            outer.addLayout(form)
            row = QtWidgets.QHBoxLayout()
            adds = {"metals": (("▭ Rectangle", "rect"), ("━ Track", "track"), ("⬠ Polygon", "polygon")),
                    "ports": (("⚡ Port", ""),), "vias": (("● Via", ""),), "dielectrics": (("▣ Dielectric", ""),)}
            for text, shape in adds[key]:
                bt = QtWidgets.QPushButton("Add " + text)
                bt.clicked.connect(lambda _=False, k=key, sh=shape: self.add(k, sh))
                row.addWidget(bt)
            row.addStretch(1)
            outer.addLayout(row)
        elif s[0] == "metals":
            m = d["metals"][s[1]]
            sh = m.get("shape", "rect")
            head(f"{SHAPE_ICONS.get(sh, '')} {m.get('name') or f'Metal {s[1] + 1}'}", "copper")
            name_field(m)
            combo(m, "level", "Copper level", levels, default=top, as_int=True)
            combo(m, "shape", "Shape", (("rect", "Rectangle"), ("track", "Track (centre line and width)"),
                                        ("polygon", "Polygon")), rebuild_form=True)
            if sh == "rect":
                text_field(m, "x", "x (mm)")
                text_field(m, "y", "y (mm)")
                combo(m, "anchor", "x, y is the", [(a, ANCHOR_NAMES[a]) for a in ANCHORS], default="c")
                text_field(m, "w", "Width along x (mm)")
                text_field(m, "l", "Length along y (mm)")
            elif sh == "track":
                points_field(m, "points", "Centre line")
                text_field(m, "width", "Track width (mm)")
            else:
                points_field(m, "points", "Corners")
            text_field(m, "conductivity", "Conductivity (S/m)", "Blank for a perfect conductor; 5.8e7 for copper",
                       placeholder="perfect conductor", optional=True)
            outer.addLayout(form)
            if sh == "rect":
                pb = QtWidgets.QPushButton("Make parameter…")
                pb.clicked.connect(self._make_parameter)
                outer.addWidget(pb, 0, Qt.AlignmentFlag.AlignLeft)
            note("Copper is a zero-thickness sheet. The anchor keeps a side or corner in place when the width "
                 "or length changes, which is what you want while tuning.")
        elif s[0] == "ports":
            p = d["ports"][s[1]]
            dr = str(p.get("dir", "z")).lower()
            head(f"⚡ {p.get('name') or f'Port {s[1] + 1}'}", "feed")
            name_field(p)
            combo(p, "dir", "Kind", (("z", "Vertical: between two copper levels"),
                                     ("x", "Gap along x on one level"), ("y", "Gap along y on one level")),
                  rebuild_form=True)
            text_field(p, "x", "x (mm)")
            text_field(p, "y", "y (mm)")
            if dr == "z":
                combo(p, "from", "From level", levels, default=0, as_int=True)
                combo(p, "to", "To level", levels, default=top, as_int=True)
            else:
                combo(p, "level", "Copper level", levels, default=top, as_int=True)
                text_field(p, "gap", "Gap (mm)", placeholder="1", optional=True)
            text_field(p, "R", "Impedance R (Ω)")
            text_field(p, "amplitude", "Amplitude", "For arrays: relative drive", placeholder="1", optional=True)
            text_field(p, "phase", "Phase (°)", "For arrays: a larger phase leads", placeholder="0", optional=True)
            outer.addLayout(form)
            note("A vertical port is a probe feed (e.g. ground to patch). A gap port drives across a gap in a "
                 "track or between two pads. Amplitude and phase drive several ports together; the phase is "
                 "exact at the centre of the sweep.")
        elif s[0] == "vias":
            v = d["vias"][s[1]]
            head(f"● Via {s[1] + 1}")
            text_field(v, "x", "x (mm)")
            text_field(v, "y", "y (mm)")
            combo(v, "from", "From level", levels, default=0, as_int=True)
            combo(v, "to", "To level", levels, default=top, as_int=True)
            text_field(v, "diameter", "Diameter (mm)")
            text_field(v, "z0", "Bottom z (mm)", "Overrides From level", placeholder="from level", optional=True)
            text_field(v, "z1", "Top z (mm)", "Overrides To level", placeholder="to level", optional=True)
            outer.addLayout(form)
            note("A via joins copper on the levels it passes through. Shorting vias, stitching rows and probe "
                 "pins are vias.")
        elif s[0] == "dielectrics":
            bk = d["dielectrics"][s[1]]
            sh = bk.get("shape", "box")
            head(f"▣ {bk.get('name') or f'Block {s[1] + 1}'}", "dielectric")
            name_field(bk)
            combo(bk, "shape", "Shape", (("box", "Box"), ("cylinder", "Cylinder (vertical axis)")),
                  rebuild_form=True)
            text_field(bk, "x", "Centre x (mm)")
            text_field(bk, "y", "Centre y (mm)")
            text_field(bk, "z", "Bottom z (mm)")
            if sh == "box":
                text_field(bk, "w", "Width along x (mm)")
                text_field(bk, "l", "Length along y (mm)")
            else:
                text_field(bk, "r", "Radius (mm)")
            text_field(bk, "h", "Height (mm)")
            text_field(bk, "eps_r", "Permittivity εr")
            text_field(bk, "tan_d", "Loss tangent tan δ")
            outer.addLayout(form)
            note("Use blocks for radomes, dielectric resonators and lenses.")
        outer.addStretch(1)
        self.form_area.setWidget(w)

    def _edited(self):
        self._refresh_labels()
        self._load_vars()
        self.designChanged.emit()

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
    def _changed(self, rebuild: bool = False):
        self._load_vars()
        if rebuild:
            self.rebuild()
        else:
            self._refresh_labels()
            self._build_form()
        self.designChanged.emit()

    def _name_changed(self):
        if self.design is not None and self.name.text().strip() != self.design.get("name"):
            self.design["name"] = self.name.text().strip()
            self.designChanged.emit()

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
        rows = self.design.get("metals") if self.design else None
        r = self._sel[1] if self._sel[0] == "metals" else -1
        if not rows or not 0 <= r < len(rows):
            QtWidgets.QMessageBox.information(self, "Make parameter", "Select a copper rectangle first.")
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
        self._changed()
        self.msg.setText(f"Added parameter {name.text().strip()} (Parameters tab). Tools ▸ Tune or Optimize "
                         "can now change it.")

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
