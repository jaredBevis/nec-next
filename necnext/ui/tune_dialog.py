"""Tools > Tune parameter: sweep a design parameter, or move it until the S11
minimum sits on a target frequency.  Every step is a full openEMS run."""
from __future__ import annotations

import threading
from typing import Callable, List, Optional

import numpy as np

from ..engines.base import Engine, EngineError
from ..ems import tune
from ..ems.model import ModelError, evaluate_design
from . import theme
from .compat import Qt, QtCore, QtWidgets, Signal


class TuneDialog(QtWidgets.QDialog):
    row = Signal(object)
    finished_ = Signal(str)

    def __init__(self, parent, design: dict, make_engine: Callable[[], Engine], z0: float = 50.0,
                 apply: Optional[Callable[[str, float], None]] = None):
        super().__init__(parent)
        self.setWindowTitle("Tune parameter (openEMS)")
        self.resize(640, 520)
        self.design = design
        self.make_engine = make_engine
        self.z0 = z0
        self.apply_cb = apply
        self.rows: List[tune.TuneRow] = []
        self._stop = False
        self._engine: Optional[Engine] = None
        self._thread: Optional[threading.Thread] = None

        lay = QtWidgets.QVBoxLayout(self)
        f = QtWidgets.QFormLayout()
        lay.addLayout(f)
        self.var = QtWidgets.QComboBox()
        try:
            syms = evaluate_design(design).symbols
        except ModelError:
            syms = {}
        for k in (design.get("variables") or {}):
            self.var.addItem(f"{k} = {syms.get(k, float('nan')):.4g}", k)
        f.addRow("Parameter", self.var)
        self.mode = QtWidgets.QComboBox()
        self.mode.addItems(["Tune: move the S11 minimum to a frequency", "Sweep: run a list of values"])
        self.mode.currentIndexChanged.connect(self._mode)
        f.addRow("Mode", self.mode)
        s = None
        try:
            s = evaluate_design(design)
        except ModelError:
            pass
        self.target = QtWidgets.QDoubleSpinBox()
        self.target.setRange(1, 100000)
        self.target.setDecimals(1)
        self.target.setSuffix(" MHz")
        self.target.setValue(0.5 * (s.f_start + s.f_stop) if s else 2450)
        f.addRow("Target", self.target)
        self.lo = QtWidgets.QDoubleSpinBox()
        self.hi = QtWidgets.QDoubleSpinBox()
        self.n = QtWidgets.QSpinBox()
        for sp in (self.lo, self.hi):
            sp.setRange(-1e6, 1e6)
            sp.setDecimals(4)
        self.n.setRange(2, 25)
        self.n.setValue(5)
        rr = QtWidgets.QHBoxLayout()
        rr.addWidget(self.lo)
        rr.addWidget(QtWidgets.QLabel("to"))
        rr.addWidget(self.hi)
        rr.addWidget(QtWidgets.QLabel("values"))
        rr.addWidget(self.n)
        self.range_w = QtWidgets.QWidget()
        self.range_w.setLayout(rr)
        rr.setContentsMargins(0, 0, 0, 0)
        f.addRow("Values", self.range_w)
        self.var.currentIndexChanged.connect(self._var_changed)
        hint = QtWidgets.QLabel("Each step is a full openEMS run, so use the coarse mesh while tuning and "
                                "check the result on the normal mesh. Make parameter on the Metal tab turns an "
                                "imported track's length into a parameter.")
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        lay.addWidget(hint)

        self.table = QtWidgets.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Value", "S11 minimum (MHz)", "S11 (dB)", "SWR ≤ 2 width (MHz)",
                                              "Z there (Ω)"])
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 1)
        self.status = QtWidgets.QLabel("")
        lay.addWidget(self.status)
        bar = QtWidgets.QHBoxLayout()
        self.b_run = QtWidgets.QPushButton("Run")
        self.b_stop = QtWidgets.QPushButton("Stop")
        self.b_apply = QtWidgets.QPushButton("Use selected value")
        self.b_close = QtWidgets.QPushButton("Close")
        self.b_stop.setEnabled(False)
        for b in (self.b_run, self.b_stop):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(self.b_apply)
        bar.addWidget(self.b_close)
        lay.addLayout(bar)
        self.b_run.clicked.connect(self.start)
        self.b_stop.clicked.connect(self.stop)
        self.b_apply.clicked.connect(self._apply)
        self.b_close.clicked.connect(self.reject)
        self.row.connect(self._add_row)
        self.finished_.connect(self._done)
        self._mode()
        self._var_changed()

    # ---------------------------------------------------------------- ui
    def _mode(self):
        tune_mode = self.mode.currentIndex() == 0
        self.target.setEnabled(tune_mode)
        self.range_w.setEnabled(not tune_mode)

    def _var_changed(self):
        k = self.var.currentData()
        if not k:
            return
        try:
            v = tune.current_value(self.design, k)
        except ModelError:
            return
        self.lo.setValue(v * 0.9)
        self.hi.setValue(v * 1.1)

    def _add_row(self, r: tune.TuneRow):
        self.rows.append(r)
        i = self.table.rowCount()
        self.table.insertRow(i)
        vals = [f"{r.value:.4g}", f"{r.f_res:.1f}", f"{r.s11_db:.1f}", f"{r.bw_mhz:.0f}" if r.bw_mhz else "—",
                f"{r.z.real:.1f} {'+' if r.z.imag >= 0 else '−'} j{abs(r.z.imag):.1f}"]
        for c, v in enumerate(vals):
            it = QtWidgets.QTableWidgetItem(v)
            it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(i, c, it)
        target = self.target.value() if self.mode.currentIndex() == 0 else None
        b = tune.best(self.rows, target)
        if b is not None:
            self.table.selectRow(self.rows.index(b))
        self.status.setText(f"{len(self.rows)} run(s) done…")

    def _done(self, err: str):
        self.b_run.setEnabled(True)
        self.b_stop.setEnabled(False)
        if err:
            self.status.setText(f"<span style='color:{theme.WARN}'>{err}</span>")
        else:
            self.status.setText(f"Finished: {len(self.rows)} run(s).")

    def _apply(self):
        r = self.table.currentRow()
        if not 0 <= r < len(self.rows) or not self.apply_cb:
            return
        self.apply_cb(self.var.currentData(), self.rows[r].value)
        self.accept()

    # ---------------------------------------------------------------- runs
    def start(self):
        var = self.var.currentData()
        if not var:
            QtWidgets.QMessageBox.information(self, "Tune parameter", "The design has no parameters yet.")
            return
        self.table.setRowCount(0)
        self.rows = []
        self._stop = False
        self.b_run.setEnabled(False)
        self.b_stop.setEnabled(True)
        self.status.setText("Running openEMS…")
        tune_mode = self.mode.currentIndex() == 0
        target = self.target.value()
        values = list(np.linspace(self.lo.value(), self.hi.value(), self.n.value()))
        design = self.design

        def factory():
            self._engine = self.make_engine()
            if self._stop:
                self._engine.cancel()
            return self._engine

        def work():
            err = ""
            try:
                if tune_mode:
                    tune.tune(design, var, target, factory, on_row=self.row.emit,
                              cancelled=lambda: self._stop, z0=self.z0)
                else:
                    tune.sweep_values(design, var, values, factory, on_row=self.row.emit,
                                      cancelled=lambda: self._stop, z0=self.z0)
            except (EngineError, ModelError) as e:
                err = "Stopped." if self._stop else str(e)
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {e}"
            try:
                self.finished_.emit(err)
            except RuntimeError:
                pass
        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop = True
        if self._engine:
            self._engine.cancel()

    def reject(self):
        self.stop()
        super().reject()
