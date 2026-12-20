#!/usr/bin/env python3
"""
__NAME__CalibrateCtrl.py — calibration panel for the __NAME__ pipeline.

It does not shell the calibration out to a terminal / tmux: "Run Calibration" calls
__NAME__Calibrate.py's calibrate() directly in a worker thread and shows
progress here. "Compute CM" and, for a pyramid, "Modulate" run the small generic apps.
"""
import argparse
import os
import signal
import subprocess
import sys

from PyQt5.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import (
    QApplication, QCheckBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QMainWindow, QProgressBar, QPushButton, QSpinBox, QVBoxLayout, QWidget
)

_here = os.path.dirname(os.path.realpath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)
from __NAME__Calibrate import calibrate                       # noqa: E402
import __NAME__Wfs as wfs                                     # noqa: E402

NAME = '__NAME__'

DARK = """
QMainWindow, QWidget { background:#1e1e1e; color:#cccccc; }
QPushButton { background:#3a3a3a; border:1px solid #555; padding:4px 8px; border-radius:3px; }
QPushButton:hover { background:#4a4a4a; }
QDoubleSpinBox, QSpinBox { background:#3a3a3a; color:#cccccc; border:1px solid #555; }
QGroupBox { border:1px solid #555; border-radius:4px; margin-top:8px; }
QGroupBox::title { subcontrol-origin:margin; left:8px; color:#aaaaaa; }
QProgressBar { background:#3a3a3a; border:1px solid #555; }
QProgressBar::chunk { background:#4a9eff; }
"""

HW_DEFAULTS = {'amp': 0.10, 'navg': 20}
SIM_DEFAULTS = {'amp': 0.05, 'navg': 3}


class Signals(QObject):
    progress = pyqtSignal(int, int)
    done = pyqtSignal(str)
    error = pyqtSignal(str)


class CalWorker(QRunnable):
    def __init__(self, opts):
        super().__init__()
        self.opts = opts
        self.signals = Signals()

    @pyqtSlot()
    def run(self):
        try:
            msg = calibrate(progress=lambda d, t: self.signals.progress.emit(d, t),
                            **self.opts)
            self.signals.done.emit(msg)
        except Exception as e:                        # noqa: BLE001
            self.signals.error.emit(str(e))


def _dspin(lo, hi, val, dec):
    s = QDoubleSpinBox(); s.setRange(lo, hi); s.setDecimals(dec)
    s.setSingleStep(10 ** -dec); s.setValue(val); s.setFixedWidth(110)
    return s


def _ispin(lo, hi, val):
    s = QSpinBox(); s.setRange(lo, hi); s.setValue(val); s.setFixedWidth(110)
    return s


class CalibrateCtrl(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f'{NAME} Calibrate')
        self.setStyleSheet(DARK)
        self.pool = QThreadPool()
        self.mod_proc = None

        central = QWidget(); self.setCentralWidget(central)
        root = QVBoxLayout(central)

        mode = QGroupBox("Mode"); ml = QFormLayout(mode)
        self.sim_cb = QCheckBox("Simulation defaults (twin)")
        self.sim_cb.setChecked(True)
        self.sim_cb.stateChanged.connect(self._apply_defaults)
        ml.addRow(self.sim_cb)
        root.addWidget(mode)

        cal = QGroupBox("Calibration"); cf = QFormLayout(cal)
        self.amp = _dspin(0.0, 10.0, SIM_DEFAULTS['amp'], 4)
        cf.addRow("Amp:", self.amp)
        self.navg = _ispin(1, 100000, SIM_DEFAULTS['navg'])
        cf.addRow("N avg / push-pull:", self.navg)
        self.skip = _ispin(1, 1000, 2)
        cf.addRow("Latency [frames]:", self.skip)
        self.svd = _dspin(0.0, 1.0, 1e-3, 5)
        cf.addRow("SVD cutoff:", self.svd)
        self.run_btn = QPushButton("Run Calibration")
        self.run_btn.clicked.connect(self.run)
        cf.addRow(self.run_btn)
        root.addWidget(cal)

        cm = QGroupBox("Command Matrix (re-invert saved IM)"); cmf = QFormLayout(cm)
        self.cm_svd = _dspin(0.0, 1.0, 1e-3, 5)
        cmf.addRow("SVD cutoff:", self.cm_svd)
        self.cm_nmodes = _ispin(1, 10000, 100)
        cmf.addRow("N modes:", self.cm_nmodes)
        cm_btn = QPushButton("Compute CM")
        cm_btn.clicked.connect(self.compute_cm)
        cmf.addRow(cm_btn)
        root.addWidget(cm)

        mod = QGroupBox("DM Modulation (disturbance channel)"); mf = QFormLayout(mod)
        self.mod_freq = _dspin(0.1, 5000.0, 10.0, 1)
        mf.addRow("Freq [Hz]:", self.mod_freq)
        self.mod_amp = _dspin(0.0, 10.0, 0.05, 4)
        mf.addRow("Amp:", self.mod_amp)
        self.mod_mode = _ispin(0, 10000, 1)
        mf.addRow("Mode:", self.mod_mode)
        row = QHBoxLayout()
        b_start = QPushButton("Start"); b_start.clicked.connect(self.mod_start)
        b_stop = QPushButton("Stop"); b_stop.clicked.connect(self.mod_stop)
        row.addWidget(b_start); row.addWidget(b_stop)
        w = QWidget(); w.setLayout(row); mf.addRow(w)
        root.addWidget(mod)
        mod.setVisible(wfs.TYPE != 'shack_hartmann')   # the DM modulation: for the pyramid

        self.bar = QProgressBar(); self.bar.setValue(0)
        root.addWidget(self.bar)
        self.status = QLabel("loop must be OPEN and the WFS fed (twin running)")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        root.addStretch()
        self.resize(380, 520)

    def _apply_defaults(self, checked):
        d = SIM_DEFAULTS if checked else HW_DEFAULTS
        self.amp.setValue(d['amp']); self.navg.setValue(d['navg'])

    def run(self):
        self.run_btn.setEnabled(False)
        self.bar.setValue(0)
        self.status.setText("calibrating...")
        w = CalWorker(dict(amp=self.amp.value(), navg=self.navg.value(),
                           skip=self.skip.value(), svd=self.svd.value()))
        w.signals.progress.connect(self._progress)
        w.signals.done.connect(self._done)
        w.signals.error.connect(self._error)
        self.pool.start(w)

    def _progress(self, done, total):
        self.bar.setMaximum(total); self.bar.setValue(done)

    def _done(self, msg):
        self.bar.setValue(self.bar.maximum())
        self.status.setText(msg + f"\nClose the loop from {NAME}Ctrl.py.")
        self.run_btn.setEnabled(True)

    def _error(self, err):
        self.status.setText("ERROR: " + err)
        self.run_btn.setEnabled(True)

    def compute_cm(self):
        try:
            out = subprocess.run(
                [f'{NAME}ComputeCM.py', '--svd', str(self.cm_svd.value()),
                 '-n', str(self.cm_nmodes.value())],
                capture_output=True, text=True, check=True)
            self.status.setText(out.stdout.strip() or "CM recomputed")
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            self.status.setText("ERROR: " + str(getattr(e, 'stderr', e)))

    def mod_start(self):
        self.mod_stop()
        self.mod_proc = subprocess.Popen(
            [f'{NAME}ModulateDM.py', str(self.mod_freq.value()),
             str(self.mod_amp.value()), str(self.mod_mode.value())])
        self.status.setText(f'modulating mode {self.mod_mode.value()} '
                            f'at {self.mod_freq.value()} Hz')

    def mod_stop(self):
        if self.mod_proc and self.mod_proc.poll() is None:
            self.mod_proc.send_signal(signal.SIGINT)
        self.mod_proc = None


EXAMPLES = """examples:
  __NAME__CalibrateCtrl.py        the calibration panel (the pipeline and a WFS source
                                  running: __NAME__Start)
  __NAME__Calibrate.py --amp 0.05 the same measurement from the command line
"""


def main():
    argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    app = QApplication(sys.argv)
    from daoAoWidgets import set_dao_icon
    set_dao_icon(app)
    win = CalibrateCtrl()
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
