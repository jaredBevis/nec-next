"""File > Import KiCad PCB: pick the antenna region and the feed, then import."""
from __future__ import annotations

import os
from typing import List, Optional, Tuple

from ..ems import kicad_import as KI
from ..ems.model import MESH_LEVELS
from . import theme
from .compat import Qt, QtCore, QtGui, QtWidgets, Signal, event_pos, exec_

FEED_KINDS = [("Across the gap between two pads", "gap"),
              ("From a pad down to the ground under it", "pad"),
              ("No port yet (add one on the Ports tab)", "")]


class CropView(QtWidgets.QWidget):
    """Top view of the board outline and pads; drag to draw the crop region."""
    cropDrawn = Signal(float, float, float, float)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(360, 300)
        self.info: Optional[KI.BoardInfo] = None
        self.crop: Optional[Tuple[float, float, float, float]] = None
        self.marks: List[Tuple[float, float]] = []
        self._drag = None

    def set_info(self, info):
        self.info = info
        self.update()

    def set_crop(self, crop):
        self.crop = crop
        self.update()

    def _frame(self):
        o = self.info.outline if self.info and self.info.outline else None
        if o is None and self.info and self.info.pads:
            xs = [p[2][0] for p in self.info.pads]
            ys = [p[2][1] for p in self.info.pads]
            o = (min(xs) - 5, min(ys) - 5, max(xs) + 5, max(ys) + 5)
        if o is None:
            return None
        m = 0.04 * max(o[2] - o[0], o[3] - o[1], 1)
        x0, y0, x1, y1 = o[0] - m, o[1] - m, o[2] + m, o[3] + m
        s = min(self.width() / (x1 - x0), self.height() / (y1 - y0))
        ox = (self.width() - s * (x1 - x0)) / 2
        oy = (self.height() - s * (y1 - y0)) / 2
        return x0, y0, s, ox, oy

    def _to_px(self, x, y, fr):
        x0, y0, s, ox, oy = fr
        return QtCore.QPointF(ox + (x - x0) * s, oy + (y - y0) * s)

    def _to_mm(self, p, fr):
        x0, y0, s, ox, oy = fr
        return x0 + (p.x() - ox) / s, y0 + (p.y() - oy) / s

    def paintEvent(self, _ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QtGui.QColor(theme.BG))
        fr = self._frame()
        if fr is None:
            p.setPen(QtGui.QColor("#888"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Choose a .kicad_pcb file")
            return
        o = self.info.outline
        if o:
            p.setPen(QtGui.QPen(QtGui.QColor("#c8b560"), 1.5))
            p.setBrush(QtGui.QColor(40, 70, 40))
            p.drawRect(QtCore.QRectF(self._to_px(o[0], o[1], fr), self._to_px(o[2], o[3], fr)))
        # copper: bottom layer first, dimmer, then top
        for top in (False, True):
            col = QtGui.QColor(208, 138, 60, 200) if top else QtGui.QColor(120, 140, 200, 110)
            fill = QtGui.QColor(col.red(), col.green(), col.blue(), 70 if top else 45)
            for on_top, kind, pts in self.info.sketch:
                if on_top != top:
                    continue
                if kind == "poly":
                    p.setPen(QtGui.QPen(col, 1))
                    p.setBrush(fill)
                    p.drawPolygon(QtGui.QPolygonF([self._to_px(x, y, fr) for x, y in pts]))
                else:
                    p.setPen(QtGui.QPen(col, max(1.0, pts[2] * fr[2]), Qt.PenStyle.SolidLine,
                                        Qt.PenCapStyle.RoundCap))
                    p.drawLine(self._to_px(*pts[0], fr), self._to_px(*pts[1], fr))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor("#d08a3c"))
        for _lbl, _net, (x, y) in self.info.pads:
            p.drawEllipse(self._to_px(x, y, fr), 2.2, 2.2)
        p.setBrush(QtGui.QColor("#5ab0ff"))
        for x, y in self.marks:
            p.drawEllipse(self._to_px(x, y, fr), 4, 4)
        c = self._drag or self.crop
        if c:
            p.setPen(QtGui.QPen(QtGui.QColor("#5ab0ff"), 2, Qt.PenStyle.DashLine))
            p.setBrush(QtGui.QColor(90, 176, 255, 40))
            p.drawRect(QtCore.QRectF(self._to_px(c[0], c[1], fr), self._to_px(c[2], c[3], fr)).normalized())
        p.setPen(QtGui.QColor("#aaa"))
        p.drawText(6, self.height() - 6, "Drag to draw the crop region (KiCad coordinates, mm)")

    def mousePressEvent(self, ev):
        fr = self._frame()
        if fr:
            x, y = self._to_mm(event_pos(ev), fr)
            self._drag = (x, y, x, y)

    def mouseMoveEvent(self, ev):
        fr = self._frame()
        if fr and self._drag:
            x, y = self._to_mm(event_pos(ev), fr)
            self._drag = (self._drag[0], self._drag[1], x, y)
            self.update()

    def mouseReleaseEvent(self, ev):
        if self._drag:
            x0, y0, x1, y1 = self._drag
            self._drag = None
            if abs(x1 - x0) > 0.5 and abs(y1 - y0) > 0.5:
                self.cropDrawn.emit(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            self.update()


class KicadImportDialog(QtWidgets.QDialog):
    def __init__(self, parent=None, start_dir: str = "", path: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Import KiCad PCB")
        self.resize(900, 620)
        self.info: Optional[KI.BoardInfo] = None
        self.report: Optional[KI.ImportReport] = None
        self.start_dir = start_dir
        lay = QtWidgets.QHBoxLayout(self)
        self.view = CropView()
        self.view.cropDrawn.connect(self._set_crop)
        lay.addWidget(self.view, 3)
        side = QtWidgets.QWidget()
        f = QtWidgets.QFormLayout(side)
        lay.addWidget(side, 2)

        row = QtWidgets.QHBoxLayout()
        self.file = QtWidgets.QLineEdit(path)
        self.file.editingFinished.connect(self._load)
        b = QtWidgets.QPushButton("Browse…")
        b.clicked.connect(self._browse)
        row.addWidget(self.file, 1)
        row.addWidget(b)
        f.addRow("Board", row)
        self.summary = QtWidgets.QLabel("")
        self.summary.setWordWrap(True)
        self.summary.setObjectName("muted")
        f.addRow(self.summary)

        self.crop = []
        grid = QtWidgets.QGridLayout()
        for i, lbl in enumerate(("x from", "y from", "x to", "y to")):
            sp = QtWidgets.QDoubleSpinBox()
            sp.setRange(-10000, 10000)
            sp.setDecimals(3)
            sp.setSuffix(" mm")
            sp.valueChanged.connect(self._crop_edited)
            self.crop.append(sp)
            grid.addWidget(QtWidgets.QLabel(lbl), i // 2, (i % 2) * 2)
            grid.addWidget(sp, i // 2, (i % 2) * 2 + 1)
        f.addRow("Crop region", grid)
        crow = QtWidgets.QHBoxLayout()
        whole = QtWidgets.QPushButton("Whole board")
        whole.clicked.connect(self._whole)
        self.margin = QtWidgets.QDoubleSpinBox()
        self.margin.setRange(1, 500)
        self.margin.setValue(20)
        self.margin.setSuffix(" mm")
        around = QtWidgets.QPushButton("Around feed ±")
        around.setToolTip("Crop a square around the feed pad, this far each way")
        around.clicked.connect(self._around)
        crow.addWidget(whole)
        crow.addWidget(around)
        crow.addWidget(self.margin)
        f.addRow("", crow)

        self.nets = QtWidgets.QLineEdit("*")
        self.nets.setToolTip("Nets to read, separated by commas; wildcards allowed (GND, /RF*). "
                             "Copper with no net is always read.")
        f.addRow("Nets", self.nets)

        self.kind = QtWidgets.QComboBox()
        for text, _k in FEED_KINDS:
            self.kind.addItem(text)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        f.addRow("Feed port", self.kind)
        self.pad_a = QtWidgets.QComboBox()
        self.pad_b = QtWidgets.QComboBox()
        for cb in (self.pad_a, self.pad_b):
            cb.setEditable(True)
            cb.setInsertPolicy(QtWidgets.QComboBox.InsertPolicy.NoInsert)
            cb.currentIndexChanged.connect(self._marks)
        f.addRow("Pad", self.pad_a)
        self.pad_b_label = QtWidgets.QLabel("Second pad")
        f.addRow(self.pad_b_label, self.pad_b)
        self.R = QtWidgets.QDoubleSpinBox()
        self.R.setRange(1, 1000)
        self.R.setValue(50)
        self.R.setSuffix(" Ω")
        f.addRow("Port impedance", self.R)

        frow = QtWidgets.QHBoxLayout()
        self.f0 = QtWidgets.QDoubleSpinBox()
        self.f1 = QtWidgets.QDoubleSpinBox()
        for sp, v in ((self.f0, 2000), (self.f1, 3000)):
            sp.setRange(1, 100000)
            sp.setDecimals(1)
            sp.setValue(v)
            sp.setSuffix(" MHz")
            frow.addWidget(sp)
        f.addRow("Frequency range", frow)
        self.mesh = QtWidgets.QComboBox()
        self.mesh.addItems(list(MESH_LEVELS))
        f.addRow("Mesh", self.mesh)
        self.drop = QtWidgets.QCheckBox("Leave out copper layers with nothing in the crop")
        self.drop.setChecked(True)
        self.drop.setToolTip("Their dielectric is merged, so thin inner prepregs don't force a tiny cell size")
        f.addRow(self.drop)

        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                        QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        bb.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setText("Import")
        bb.accepted.connect(self._import)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self._kind_changed()
        if path:
            self._load()

    # ------------------------------------------------------------------ helpers
    def _browse(self):
        fn, _ = QtWidgets.QFileDialog.getOpenFileName(self, "KiCad board", self.start_dir,
                                                      "KiCad PCB (*.kicad_pcb);;All files (*)")
        if fn:
            self.file.setText(fn)
            self._load()

    def _load(self):
        path = self.file.text().strip()
        if not path or (self.info and self.info.path == path):
            return
        try:
            self.info = KI.board_info(path)
        except Exception as e:  # noqa: BLE001 - any parse problem is shown to the user
            self.info = None
            self.summary.setText(f"<span style='color:{theme.WARN}'>Could not read the board: {e}</span>")
            self.view.set_info(None)
            return
        i = self.info
        stack = " / ".join(f"{d.thickness:g} mm εr {d.eps_r:g}" for d in i.dielectrics)
        size = (f"{i.outline[2] - i.outline[0]:g} × {i.outline[3] - i.outline[1]:g} mm"
                if i.outline else "no outline")
        self.summary.setText(f"{len(i.copper)} copper layers ({stack}), {len(i.nets)} nets, "
                             f"{len(i.pads)} pads, {size}.")
        for cb in (self.pad_a, self.pad_b):
            cb.blockSignals(True)
            cb.clear()
            for lbl, net, _xy in i.pads:
                cb.addItem(f"{lbl}  ({net or 'no net'})", lbl)
            cb.blockSignals(False)
        # a sensible guess: a pad whose net looks like RF/antenna, and a ground pad of the same part
        rf = [k for k, (lbl, net, _xy) in enumerate(i.pads)
              if any(t in net.upper() for t in ("ANT", "RF"))]
        if rf:
            self.pad_a.setCurrentIndex(rf[0])
            ref = i.pads[rf[0]][0].split(".")[0]
            other = [k for k, (lbl, _n, _xy) in enumerate(i.pads) if lbl.split(".")[0] == ref and k != rf[0]]
            if other:
                self.pad_b.setCurrentIndex(other[0])
        self.view.set_info(i)
        self._whole()
        self._marks()

    def _set_crop(self, x0, y0, x1, y1):
        for sp, v in zip(self.crop, (x0, y0, x1, y1)):
            sp.blockSignals(True)
            sp.setValue(v)
            sp.blockSignals(False)
        self.view.set_crop((x0, y0, x1, y1))

    def _crop_edited(self):
        v = [sp.value() for sp in self.crop]
        self.view.set_crop((min(v[0], v[2]), min(v[1], v[3]), max(v[0], v[2]), max(v[1], v[3])))

    def _whole(self):
        if self.info and self.info.outline:
            self._set_crop(*self.info.outline)

    def _pad_xy(self, cb):
        lbl = cb.currentData()
        for p in (self.info.pads if self.info else []):
            if p[0] == lbl:
                return p[2]
        return None

    def _around(self):
        xy = self._pad_xy(self.pad_a)
        if xy is None:
            return
        m = self.margin.value()
        x0, y0, x1, y1 = xy[0] - m, xy[1] - m, xy[0] + m, xy[1] + m
        o = self.info.outline
        if o:
            x0, y0, x1, y1 = max(x0, o[0]), max(y0, o[1]), min(x1, o[2]), min(y1, o[3])
        self._set_crop(x0, y0, x1, y1)

    def _kind_changed(self):
        k = FEED_KINDS[self.kind.currentIndex()][1]
        self.pad_a.setEnabled(bool(k))
        self.pad_b.setVisible(k == "gap")
        self.pad_b_label.setVisible(k == "gap")
        self._marks()

    def _marks(self):
        k = FEED_KINDS[self.kind.currentIndex()][1]
        marks = []
        for cb in ((self.pad_a, self.pad_b) if k == "gap" else (self.pad_a,) if k else ()):
            xy = self._pad_xy(cb)
            if xy:
                marks.append(xy)
        self.view.marks = marks
        self.view.update()

    def options(self) -> KI.ImportOptions:
        k = FEED_KINDS[self.kind.currentIndex()][1]
        ports = []
        if k:
            ports = [KI.PortSpec(k, self.pad_a.currentData() or self.pad_a.currentText().split()[0],
                                 (self.pad_b.currentData() or self.pad_b.currentText().split()[0]) if k == "gap" else "",
                                 self.R.value())]
        v = [sp.value() for sp in self.crop]
        nets = [n.strip() for n in self.nets.text().split(",") if n.strip()] or ["*"]
        return KI.ImportOptions(crop=(v[0], v[1], v[2], v[3]), nets=nets, ports=ports,
                                f_start=self.f0.value(), f_stop=self.f1.value(),
                                drop_empty_layers=self.drop.isChecked(), mesh=self.mesh.currentText())

    def _import(self):
        if not self.info:
            QtWidgets.QMessageBox.warning(self, "Import KiCad PCB", "Choose a .kicad_pcb file first.")
            return
        if self.f1.value() <= self.f0.value():
            QtWidgets.QMessageBox.warning(self, "Import KiCad PCB", "The stop frequency must be above the start.")
            return
        try:
            QtWidgets.QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            self.report = KI.import_board(self.info.path, self.options())
        except Exception as e:  # noqa: BLE001
            QtWidgets.QApplication.restoreOverrideCursor()
            QtWidgets.QMessageBox.warning(self, "Import KiCad PCB", str(e))
            return
        QtWidgets.QApplication.restoreOverrideCursor()
        self.accept()


def run(parent, start_dir="") -> Optional[KI.ImportReport]:
    dlg = KicadImportDialog(parent, start_dir)
    if exec_(dlg):
        return dlg.report
    return None
