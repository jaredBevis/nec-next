"""Tools > Optimize: change several variables at once to meet a weighted list of
goals (SWR across one or more bands, gain, front/back).  Both engines."""
from __future__ import annotations

import math
import threading
from typing import Callable, List, Optional

from .. import optimize as O
from ..deck import evaluate
from ..engines.base import EngineError
from . import theme
from .compat import Qt, QtGui, QtWidgets, Signal

KIND_KEYS = list(O.GOAL_KINDS)


# editors inside table cells: the app style's padding and border leave no room for
# the text in a table row, so cell editors get a flat, tight style and the rows are
# sized to fit them
CELL_STYLE = ("QDoubleSpinBox, QComboBox, QCheckBox { padding: 1px 4px; border-radius: 0; "
              "border: 1px solid transparent; }"
              "QDoubleSpinBox:focus, QComboBox:focus { border-color: %s; }")


def _fit_rows(table: QtWidgets.QTableWidget):
    h = QtWidgets.QDoubleSpinBox().sizeHint().height()
    h = max(h, QtWidgets.QComboBox().sizeHint().height(), table.fontMetrics().height() + 12)
    table.verticalHeader().setDefaultSectionSize(h + 2)
    table.verticalHeader().setMinimumSectionSize(h + 2)
    table.setStyleSheet(CELL_STYLE % theme.ACCENT)


class NumBox(QtWidgets.QDoubleSpinBox):
    """Number box that takes and shows any magnitude: 1.5e-6, 2.2e9, 1.5u, 10k,
    or a plain number.  The arrows step the second significant digit."""

    def __init__(self):
        super().__init__()
        self.setDecimals(15)

    def textFromValue(self, v):
        if self.decimals() == 0:
            return f"{v:.0f}"
        return f"{v:.6g}"

    def valueFromText(self, text):
        try:
            return evaluate(text.replace(self.suffix(), "").strip(), {})
        except Exception:  # noqa: BLE001
            return self.value()

    def validate(self, text, pos):
        t = text.replace(self.suffix(), "").strip() if self.suffix() else text.strip()
        try:
            evaluate(t, {})
            return QtGui.QValidator.State.Acceptable, text, pos
        except Exception:  # noqa: BLE001
            return QtGui.QValidator.State.Intermediate, text, pos

    def fixup(self, text):
        return self.textFromValue(self.value())

    def stepBy(self, steps):
        v = self.value()
        if self.decimals() == 0 or v == 0:
            step = 1.0 if self.decimals() == 0 else self.singleStep()
        else:
            step = 10.0 ** (math.floor(math.log10(abs(v))) - 1)
        self.setValue(v + steps * step)


def _spin(lo, hi, val, dec=3, suffix=""):
    sp = NumBox()
    sp.setRange(lo, hi)
    sp.setValue(val)
    if suffix:
        sp.setSuffix(suffix)
    # keep the arrows: with NoButtons and the app style sheet Qt squeezes the text
    # field to one pixel, so the value is invisible
    return sp


class OptimizeDialog(QtWidgets.QDialog):
    evaluated = Signal(object, object)
    finished_ = Signal(str)

    def __init__(self, parent, model: O.Model, z0: float = 50.0,
                 apply: Optional[Callable[[dict], None]] = None, goals: Optional[List[O.Goal]] = None,
                 setup: Optional[dict] = None, save_setup: Optional[Callable[[dict], None]] = None):
        super().__init__(parent)
        self.setWindowTitle(f"Optimize ({model.kind})")
        self.resize(820, 720)
        self.model = model
        self.z0 = z0
        self.apply_cb = apply
        self.save_cb = save_setup
        setup = setup or {}
        saved_vars = setup.get("vars") or {}
        self.best: Optional[O.Evaluation] = None
        self.n_runs = 0
        self._stop = False
        self._engine = None
        lay = QtWidgets.QVBoxLayout(self)

        # variables
        lay.addWidget(QtWidgets.QLabel("<b>Variables to change</b> (tick, and set the limits)"))
        try:
            vals = model.values()
        except O.OptimizeError:
            vals = {}
        names = model.variables()
        self.vars = QtWidgets.QTableWidget(len(names), 5)
        self.vars.setHorizontalHeaderLabels(["Variable", "Now", "From", "To", "Integer only"])
        self.vars.horizontalHeader().setStretchLastSection(True)
        self.vars.verticalHeader().hide()
        self.vars.setColumnWidth(0, 160)
        self.vars.setColumnWidth(1, 110)
        self.vars.setColumnWidth(2, 140)
        self.vars.setColumnWidth(3, 140)
        _fit_rows(self.vars)
        self._var_rows = []
        self._int = {}
        for r, n in enumerate(names):
            v = vals.get(n, 0.0)
            cb = QtWidgets.QCheckBox(n)
            cb.setToolTip(f"Let the optimizer change {n}")
            self.vars.setCellWidget(r, 0, cb)
            now = QtWidgets.QTableWidgetItem(f"{v:.6g}")
            now.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.vars.setItem(r, 1, now)
            d = abs(v) * 0.2 or 1.0
            sv = saved_vars.get(n) or {}
            lo = _spin(-1e15, 1e15, float(sv.get("lo", v - d)), 4)
            hi = _spin(-1e15, 1e15, float(sv.get("hi", v + d)), 4)
            cb.setChecked(bool(sv.get("on", False)))
            self.vars.setCellWidget(r, 2, lo)
            self.vars.setCellWidget(r, 3, hi)
            ib = QtWidgets.QCheckBox()
            ib.setToolTip(f"Only try whole numbers for {n} (turns, a transformer ratio…)")
            ib.toggled.connect(lambda on, a=lo, b=hi: self._integer_changed(on, a, b))
            ib.setChecked(bool(sv.get("int", False)))
            self.vars.setCellWidget(r, 4, ib)
            self._int[n] = ib
            self._var_rows.append((n, cb, now, lo, hi))
        lay.addWidget(self.vars, 2)

        # goals
        head = QtWidgets.QHBoxLayout()
        head.addWidget(QtWidgets.QLabel("<b>Goals</b> (all at once; a larger weight matters more)"))
        head.addStretch(1)
        add = QtWidgets.QPushButton("Add goal")
        rem = QtWidgets.QPushButton("Remove")
        add.clicked.connect(lambda: self._add_goal(None))
        rem.clicked.connect(self._remove_goal)
        head.addWidget(add)
        head.addWidget(rem)
        lay.addLayout(head)
        self.goals = QtWidgets.QTableWidget(0, 6)
        self.goals.setHorizontalHeaderLabels(["Goal", "From (MHz)", "To (MHz)", "Target", "Weight", "Result"])
        self.goals.horizontalHeader().setStretchLastSection(True)
        self.goals.verticalHeader().hide()
        for c, wd in enumerate((190, 110, 110, 90, 80)):
            self.goals.setColumnWidth(c, wd)
        _fit_rows(self.goals)
        lay.addWidget(self.goals, 2)
        f_lo, f_hi = model.freq_range()
        if goals is None and setup.get("goals"):
            goals = []
            for gd in setup["goals"]:
                try:
                    if gd.get("kind") in O.GOAL_KINDS:
                        goals.append(O.Goal(gd["kind"], float(gd["f_lo"]), float(gd.get("f_hi", 0.0)),
                                            float(gd.get("target", 2.0)), float(gd.get("weight", 1.0))))
                except (KeyError, TypeError, ValueError):
                    pass
        for g in goals or [O.Goal("swr", f_lo, f_hi, 2.0)]:
            self._add_goal(g)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("At most"))
        self.max_runs = QtWidgets.QSpinBox()
        self.max_runs.setRange(5, 5000)
        self.max_runs.setValue(int(setup.get("max_runs") or (200 if model.fast else 40)))
        row.addWidget(self.max_runs)
        row.addWidget(QtWidgets.QLabel("runs"))
        row.addStretch(1)
        lay.addLayout(row)
        hint = QtWidgets.QLabel(
            "The optimizer (Nelder-Mead within your limits) stops when every goal is met, when it stops "
            "improving, or after the run limit. SWR is checked at 11 points across each band. "
            + ("Each NEC2c run takes milliseconds, so a few hundred runs is fine."
               if model.fast else "Each openEMS run takes seconds to minutes: use the coarse mesh, few "
                                  "variables and a small run limit, and check the result on the normal mesh."))
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        lay.addWidget(hint)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        bar = QtWidgets.QHBoxLayout()
        self.b_run = QtWidgets.QPushButton("Run")
        self.b_stop = QtWidgets.QPushButton("Stop")
        self.b_stop.setEnabled(False)
        self.b_apply = QtWidgets.QPushButton("Use best values")
        self.b_apply.setEnabled(False)
        close = QtWidgets.QPushButton("Close")
        for b in (self.b_run, self.b_stop):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(self.b_apply)
        bar.addWidget(close)
        lay.addLayout(bar)
        self.b_run.clicked.connect(self.start)
        self.b_stop.clicked.connect(self.stop)
        self.b_apply.clicked.connect(self._apply)
        close.clicked.connect(self.reject)
        self.evaluated.connect(self._on_eval)
        self.finished_.connect(self._done)
        self.finished.connect(lambda _r: self._save())
        self._initial = self.setup()
        dropped = sorted(set(saved_vars) - set(names))
        if dropped:
            self.status.setText("Left out of the saved setup because the design no longer has them: "
                                + ", ".join(dropped) + ".")

    @staticmethod
    def _integer_changed(on: bool, lo, hi):
        for sp in (lo, hi):
            sp.setDecimals(0 if on else 15)

    # ---------------------------------------------------------------- setup
    def setup(self) -> dict:
        """Everything the user set up, to restore next time (saved with the design)."""
        return {"vars": {n: {"on": cb.isChecked(), "lo": lo.value(), "hi": hi.value(),
                             "int": self._int[n].isChecked()}
                         for n, cb, _now, lo, hi in self._var_rows},
                "goals": [{"kind": g.kind, "f_lo": g.f_lo, "f_hi": g.f_hi, "target": g.target,
                           "weight": g.weight} for g in self.goal_list()],
                "max_runs": self.max_runs.value()}

    def _save(self):
        st = self.setup()
        if self.save_cb and st != self._initial:      # opening and closing alone changes nothing
            self.save_cb(st)
            self._initial = st

    # ---------------------------------------------------------------- goals table
    def _add_goal(self, g: Optional[O.Goal]):
        if g is None:
            lo, hi = self.model.freq_range()
            g = O.Goal("swr", lo, hi, 2.0)
        r = self.goals.rowCount()
        self.goals.insertRow(r)
        kind = QtWidgets.QComboBox()
        for k in KIND_KEYS:
            kind.addItem(O.GOAL_KINDS[k], k)
        kind.setCurrentIndex(KIND_KEYS.index(g.kind))
        f0, f1 = _spin(0, 1e6, g.f_lo, 4), _spin(0, 1e6, g.f_hi or g.f_lo, 4)
        tgt, w = _spin(-100, 1000, g.target, 2), _spin(0, 1000, g.weight, 2)
        kind.currentIndexChanged.connect(lambda _i, k=kind, b=f1, t=tgt: self._kind_changed(k, b, t))
        for c, wdg in enumerate((kind, f0, f1, tgt, w)):
            self.goals.setCellWidget(r, c, wdg)
        self.goals.setItem(r, 5, QtWidgets.QTableWidgetItem(""))
        self._kind_changed(kind, f1, None)

    @staticmethod
    def _kind_changed(kind, f_hi, tgt):
        k = kind.currentData()
        f_hi.setEnabled(k == "swr")
        if tgt is not None:
            tgt.setValue({"swr": 2.0, "gain": 6.0, "fb": 15.0}[k])

    def _remove_goal(self):
        r = self.goals.currentRow()
        if r < 0:
            r = self.goals.rowCount() - 1
        if r >= 0:
            self.goals.removeRow(r)

    def goal_list(self) -> List[O.Goal]:
        out = []
        for r in range(self.goals.rowCount()):
            kind, f0, f1, tgt, w = (self.goals.cellWidget(r, c) for c in range(5))
            k = kind.currentData()
            lo, hi = f0.value(), f1.value()
            if k == "swr" and hi < lo:
                lo, hi = hi, lo
            out.append(O.Goal(k, lo, hi if k == "swr" else 0.0, tgt.value(), w.value()))
        return out

    def ranges(self) -> List[O.VarRange]:
        return [O.VarRange(n, lo.value(), hi.value(), self._int[n].isChecked())
                for n, cb, _now, lo, hi in self._var_rows
                if cb.isChecked()]

    # ---------------------------------------------------------------- run
    def start(self):
        ranges, goals = self.ranges(), self.goal_list()
        if not ranges:
            QtWidgets.QMessageBox.information(self, "Optimize", "Tick at least one variable to change.")
            return
        if not goals:
            QtWidgets.QMessageBox.information(self, "Optimize", "Add at least one goal.")
            return
        self._save()
        self._stop = False
        self.best = None
        self.n_runs = 0
        self.b_run.setEnabled(False)
        self.b_stop.setEnabled(True)
        self.b_apply.setEnabled(False)
        self.status.setText("Running…")
        model = self.model
        make = model.make_engine
        max_runs = self.max_runs.value()

        def factory():
            self._engine = make()
            if self._stop:
                self._engine.cancel()
            return self._engine

        def work():
            err = ""
            model.make_engine = factory
            try:
                O.optimize(model, ranges, goals, max_evals=max_runs, z0=self.z0,
                           on_eval=lambda ev, best: self.evaluated.emit(ev, best),
                           cancelled=lambda: self._stop)
            except (EngineError, O.OptimizeError) as e:
                err = "Stopped." if self._stop else str(e)
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {e}"
            finally:
                model.make_engine = make
            try:
                self.finished_.emit(err)
            except RuntimeError:
                pass
        threading.Thread(target=work, daemon=True).start()

    def stop(self):
        self._stop = True
        if self._engine:
            self._engine.cancel()

    def reject(self):
        self.stop()
        super().reject()

    def _on_eval(self, ev: O.Evaluation, best: O.Evaluation):
        self.n_runs += 1
        self.best = best
        met = sum(g.met for g in best.goals)
        self.status.setText(f"Run {self.n_runs}: best so far meets {met} of {len(best.goals)} goals "
                            f"(cost {best.cost:.4g}). "
                            + ", ".join(f"{k} = {v:.4g}" for k, v in best.values.items()))
        for r, gr in enumerate(best.goals):
            if r < self.goals.rowCount():
                unit = "" if gr.goal.kind == "swr" else (" dBi" if gr.goal.kind == "gain" else " dB")
                what = "worst SWR " if gr.goal.kind == "swr" else ""
                it = QtWidgets.QTableWidgetItem(f"{'✓' if gr.met else '✗'} {what}{gr.value:.2f}{unit}")
                it.setForeground(QtGui.QBrush(QtGui.QColor(theme.GOOD if gr.met else theme.BAD)))
                self.goals.setItem(r, 5, it)

    def _done(self, err: str):
        self.b_run.setEnabled(True)
        self.b_stop.setEnabled(False)
        self.b_apply.setEnabled(self.best is not None)
        if err:
            self.status.setText(f"<span style='color:{theme.WARN}'>{err}</span>")
            return
        if self.best is not None:
            met = sum(g.met for g in self.best.goals)
            self.status.setText(
                f"Finished after {self.n_runs} runs. The best design meets {met} of {len(self.best.goals)} goals"
                + (": all met." if met == len(self.best.goals) else ". Widen the limits, relax a target or "
                   "change the weights, and run again from the best values.")
                + "  " + ", ".join(f"{k} = {v:.4g}" for k, v in self.best.values.items()))

    def _apply(self):
        if self.best is None or not self.apply_cb:
            return
        self.apply_cb(dict(self.best.values))
        for n, _cb, now, _lo, _hi in self._var_rows:
            if n in self.best.values:
                now.setText(f"{self.best.values[n]:.6g}")
        self.status.setText("Applied the best values to the design.")
