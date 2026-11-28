"""Tools > Port coupling: the S matrix of a multi-port openEMS design (one run
per port, each driven alone with the others terminated), with Touchstone export."""
from __future__ import annotations

import os
import threading
from typing import Callable, Optional

import numpy as np

from ..engines.base import EngineError
from ..ems import results
from ..ems.model import ModelError, evaluate_design
from . import theme
from .compat import Qt, QtWidgets, Signal, pg
from .plots import _style_plot

COLORS = ["#38bdf8", "#f472b6", "#a3e635", "#fbbf24", "#c084fc", "#34d399", "#f87171", "#e5e7eb"]


class CouplingDialog(QtWidgets.QDialog):
    done_ = Signal(object, str)
    progress_ = Signal(str)

    def __init__(self, parent, design: dict, make_engine: Callable, steps: int = 201, f_mark: float = 0.0):
        super().__init__(parent)
        self.setWindowTitle("Port coupling (openEMS)")
        self.resize(760, 640)
        self.design = design
        self.make_engine = make_engine
        self.steps = steps
        self.freqs = None
        self.S = None
        self._engine = None
        s = evaluate_design(design)
        self.solid = s
        self.names = [p.name or f"Port {i + 1}" for i, p in enumerate(s.ports)]

        lay = QtWidgets.QVBoxLayout(self)
        info = QtWidgets.QLabel(f"{len(self.names)} ports: one openEMS run per port, each driven alone with the "
                                "others terminated in their own resistance. S parameters use each port's "
                                "resistance as its reference.")
        info.setWordWrap(True)
        info.setObjectName("muted")
        lay.addWidget(info)
        self.plot = pg.PlotWidget()
        _style_plot(self.plot.getPlotItem(), "|S| (dB)", "MHz")
        self.plot.addLegend(offset=(-10, 10))
        lay.addWidget(self.plot, 3)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Matrix at"))
        self.f = QtWidgets.QDoubleSpinBox()
        self.f.setRange(s.f_start, s.f_stop)
        self.f.setDecimals(1)
        self.f.setSuffix(" MHz")
        self.f.setValue(f_mark if s.f_start <= f_mark <= s.f_stop else 0.5 * (s.f_start + s.f_stop))
        self.f.valueChanged.connect(self._fill_table)
        row.addWidget(self.f)
        row.addStretch(1)
        lay.addLayout(row)
        n = len(self.names)
        self.table = QtWidgets.QTableWidget(n, n)
        self.table.setHorizontalHeaderLabels([f"from {i + 1}" for i in range(n)])
        self.table.setVerticalHeaderLabels([f"to {i + 1}: {nm}" for i, nm in enumerate(self.names)])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 2)
        self.status = QtWidgets.QLabel("")
        lay.addWidget(self.status)
        bar = QtWidgets.QHBoxLayout()
        self.b_run = QtWidgets.QPushButton("Run")
        self.b_stop = QtWidgets.QPushButton("Stop")
        self.b_stop.setEnabled(False)
        self.b_save = QtWidgets.QPushButton(f"Save Touchstone (.s{n}p)…")
        self.b_save.setEnabled(False)
        close = QtWidgets.QPushButton("Close")
        for b in (self.b_run, self.b_stop):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(self.b_save)
        bar.addWidget(close)
        lay.addLayout(bar)
        self.b_run.clicked.connect(self.start)
        self.b_stop.clicked.connect(self.stop)
        self.b_save.clicked.connect(self.save)
        close.clicked.connect(self.reject)
        self.done_.connect(self._done)
        self.progress_.connect(self.status.setText)

    def start(self):
        self.b_run.setEnabled(False)
        self.b_stop.setEnabled(True)
        self.status.setText("Running openEMS…")
        s = self.solid

        def work():
            try:
                self._engine = self.make_engine(lambda _f, m: self.progress_.emit(m))
                out = self._engine.s_params(self.design, s.f_start, s.f_stop, self.steps)
                err = ""
            except (EngineError, ModelError) as e:
                out, err = None, str(e)
            except Exception as e:  # noqa: BLE001
                out, err = None, f"{type(e).__name__}: {e}"
            try:
                self.done_.emit(out, err)
            except RuntimeError:
                pass
        threading.Thread(target=work, daemon=True).start()

    def stop(self):
        if self._engine:
            self._engine.cancel()

    def reject(self):
        self.stop()
        super().reject()

    def _done(self, out, err):
        self.b_run.setEnabled(True)
        self.b_stop.setEnabled(False)
        if err:
            self.status.setText(f"<span style='color:{theme.WARN}'>{err}</span>")
            return
        self.freqs, self.S, _log = out
        self.b_save.setEnabled(True)
        n = self.S.shape[0]
        self.plot.clear()
        k = 0
        f = np.asarray(self.freqs)
        for i in range(n):
            for j in range(i + 1):
                db = 20 * np.log10(np.maximum(np.abs(self.S[i, j]), 1e-9))
                pen = pg.mkPen(COLORS[k % len(COLORS)], width=2 if i == j else 1.5,
                               style=Qt.PenStyle.SolidLine if i == j else Qt.PenStyle.DashLine)
                self.plot.plot(f, db, pen=pen, name=f"S{i + 1}{j + 1}")
                k += 1
        worst = max((float(np.max(np.abs(self.S[i, j]))), i, j)
                    for i in range(n) for j in range(n) if i != j) if n > 1 else None
        msg = "Done."
        if worst:
            msg += (f" Strongest coupling {20 * np.log10(max(worst[0], 1e-9)):.1f} dB "
                    f"(S{worst[1] + 1}{worst[2] + 1}).")
        self.status.setText(msg)
        self._fill_table()

    def _fill_table(self):
        if self.S is None:
            return
        k = int(np.argmin(np.abs(np.asarray(self.freqs) - self.f.value())))
        n = self.S.shape[0]
        for i in range(n):
            for j in range(n):
                v = self.S[i, j, k]
                it = QtWidgets.QTableWidgetItem(f"{20 * np.log10(max(abs(v), 1e-9)):.1f} dB  ∠{np.degrees(np.angle(v)):.0f}°")
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(i, j, it)

    def save(self):
        if self.S is None:
            return
        n = self.S.shape[0]
        base = "".join(c for c in (self.design.get("name") or "design") if c.isalnum() or c in " -_").strip()
        fn, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save Touchstone", f"{base}.s{n}p",
                                                      f"Touchstone (*.s{n}p)")
        if not fn:
            return
        Rs = sorted({p.R for p in self.solid.ports})
        note = f"Design: {self.design.get('name', '')}"
        if len(Rs) > 1:
            note += f"\nPorts have different resistances ({', '.join(f'{r:g}' for r in Rs)} ohm); " \
                    "each port's own resistance is its reference."
        results.write_touchstone(fn, self.freqs, self.S, self.solid.ports[0].R, note)
        self.status.setText(f"Saved {os.path.basename(fn)}")
