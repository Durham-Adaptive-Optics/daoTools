#!/usr/bin/env python3
"""
__NAME__DmCtrl.py — small DM control panel for the __NAME__ pipeline.

Self-contained (no .ui file). Sliders drive the first modes of the M2A basis;
the resulting actuator command  cmd = M2A @ modes  is written to the manual DM
channel /tmp/__NAME__DmCmd01.im.shm, which daoShmCombiner sums into
/tmp/__NAME__DmCmd.im.shm alongside the closed loop — so you can poke modes
while the loop runs.

M2A is zero until you populate it (twin: __NAME__TwinLoadM2A.py, or start the
twin) — with a zero M2A the sliders do nothing.

    __NAME__DmCtrl.py
"""
import argparse
import sys

import dao
import numpy as np
import pyqtgraph as pg
from PyQt5.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget
)
from PyQt5.QtCore import Qt

DM_CMD = '/tmp/__NAME__DmCmd01.im.shm'   # manual channel; combiner sums it into __NAME__DmCmd
M2A = '/tmp/__NAME__M2A.im.shm'

N_SLIDERS = 8
AMP_RANGE = 1.0          # slider ends map to +/- AMP_RANGE (modal units)

DARK = """
QWidget { background:#1e1e1e; color:#cccccc; }
QPushButton { background:#3a3a3a; border:1px solid #555; padding:4px 8px; border-radius:3px; }
QPushButton:hover { background:#4a4a4a; }
QSlider::groove:vertical { background:#3a3a3a; width:6px; border-radius:3px; }
QSlider::handle:vertical { background:#4a9eff; height:14px; margin:0 -4px; border-radius:7px; }
"""


class DmCtrl(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("__NAME__ DM control")
        self.setStyleSheet(DARK)

        self.shmCmd = dao.shm(DM_CMD)
        self.shmM2A = dao.shm(M2A)
        self.m2a = np.asarray(self.shmM2A.get_data(), dtype=np.float32)
        self.nAct, self.nModes = self.m2a.shape
        self.n = min(N_SLIDERS, self.nModes)
        self.z = np.zeros(self.nModes, dtype=np.float32)

        root = QVBoxLayout(self)

        sliders = QHBoxLayout()
        self.sliders, self.labels = [], []
        for k in range(self.n):
            col = QVBoxLayout()
            s = QSlider(Qt.Vertical)
            s.setRange(-100, 100)
            s.setValue(0)
            s.valueChanged.connect(self._changed)
            lab = QLabel(f"m{k}\n0.00")
            lab.setAlignment(Qt.AlignHCenter)
            col.addWidget(s, alignment=Qt.AlignHCenter)
            col.addWidget(lab)
            sliders.addLayout(col)
            self.sliders.append(s)
            self.labels.append(lab)
        root.addLayout(sliders)

        self.plot = pg.PlotWidget(title="DM command (actuators)")
        self.bars = pg.BarGraphItem(x=np.arange(self.nAct), height=np.zeros(self.nAct), width=0.8)
        self.plot.addItem(self.bars)
        self.plot.setMaximumHeight(180)
        root.addWidget(self.plot)

        reset = QPushButton("Reset")
        reset.clicked.connect(self._reset)
        root.addWidget(reset)

        if not np.any(self.m2a):
            root.addWidget(QLabel("M2A is all zeros — run __NAME__TwinLoadM2A.py"))

        self._send()

    def _changed(self):
        for k, s in enumerate(self.sliders):
            self.z[k] = s.value() / 100.0 * AMP_RANGE
            self.labels[k].setText(f"m{k}\n{self.z[k]:+.2f}")
        self._send()

    def _reset(self):
        for s in self.sliders:
            s.blockSignals(True)
            s.setValue(0)
            s.blockSignals(False)
        self.z[:] = 0
        for k in range(self.n):
            self.labels[k].setText(f"m{k}\n+0.00")
        self._send()

    def _send(self):
        cmd = (self.m2a @ self.z).astype(np.float32).reshape(self.nAct, 1)
        self.shmCmd.set_data(cmd)
        self.bars.setOpts(height=cmd.ravel())


EXAMPLES = """examples:
  __NAME__DmCtrl.py               the DM panel (M2A set: __NAME__Calibrate.py or the twin)
  __NAME__TwinLoadM2A.py && __NAME__DmCtrl.py   a KL basis first, then the panel
"""


def main():
    argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    app = QApplication(sys.argv)
    from daoAoWidgets import set_dao_icon
    set_dao_icon(app)
    w = DmCtrl()
    w.resize(520, 420)
    w.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
