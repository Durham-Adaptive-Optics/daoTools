#!/usr/bin/env python3
"""
__NAME__TwinCtrl.py -- the __NAME__ OOPAO twin's control panel.

Start / restart / stop the twin (__NAME__TwinStart, __NAME__TwinStop), and its turbulence
while it runs, through the shared memories __NAME__Twin.py reads each step:

    /tmp/__NAME__TwinAtmEnable.im.shm   0 / 1     atmosphere off / on
    /tmp/__NAME__TwinAtmR0.im.shm       [m]       Fried parameter @ 500 nm
    /tmp/__NAME__TwinAtmWind.im.shm     [m/s]     wind speed (first layer, the others in ratio)
    /tmp/__NAME__TwinAtmSeed.im.shm     uint      changed: a new phase screen

The live controls are greyed until the twin has created them.
"""
import argparse
import os
import subprocess
import sys
import time

import numpy as np
from PyQt5 import QtCore
from PyQt5.QtWidgets import (
    QApplication, QCheckBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QMainWindow, QPushButton, QVBoxLayout, QWidget,
)

import dao

try:
    from daoAoWidgets import set_dao_icon
except ImportError:
    set_dao_icon = None

NAME = '__NAME__'
SESSION = f'{NAME}Twin'
ATM = f'/tmp/{NAME}TwinAtmEnable.im.shm'
R0 = f'/tmp/{NAME}TwinAtmR0.im.shm'
WIND = f'/tmp/{NAME}TwinAtmWind.im.shm'
SEED = f'/tmp/{NAME}TwinAtmSeed.im.shm'

STYLE = """
    QMainWindow, QWidget { background-color:#1e1e1e; color:#cccccc; }
    QGroupBox { border:1px solid #2dd4bf; border-radius:6px; margin-top:10px; padding-top:6px; }
    QGroupBox::title { subcontrol-origin: margin; left: 8px; color:#2dd4bf; font-weight:bold; }
    QPushButton { background-color:#3a3a3a; color:#cccccc; border:1px solid #555; padding:5px 10px;
                  border-radius:3px; }
    QPushButton:hover { background-color:#4a4a4a; }
    QPushButton:disabled, QLabel:disabled, QCheckBox:disabled { color:#666666; }
    QDoubleSpinBox { background-color:#3a3a3a; color:#cccccc; border:1px solid #555; }
    QDoubleSpinBox:disabled { color:#666666; border-color:#444444; }
    QCheckBox::indicator { width:13px; height:13px; border:1px solid #888; background:#2a2a2a; border-radius:2px; }
    QCheckBox::indicator:checked { background:#3fae63; border-color:#3fae63; }
    QCheckBox::indicator:disabled { border-color:#555; background:#262626; }
"""


def seeing(r0):
    """Seeing [arcsec] at 500 nm for r0 [m]: 0.98 lambda / r0."""
    return 0.98 * 0.5e-6 / r0 * 206265 if r0 > 0 else float('nan')


RUNNING_EVERY = 2.0                                  # [s] between two tmux has-session


def running():
    return subprocess.run(['tmux', 'has-session', '-t', f'={SESSION}'], capture_output=True).returncode == 0


class TwinCtrl(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f'{NAME} twin')
        self._shms = {}                               # path -> (creation time, open dao.shm)
        self._running, self._runningAt = False, 0.0
        self.setStyleSheet(STYLE)
        root = QWidget()
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)

        # life: start, restart, stop
        life = QGroupBox(f'OOPAO twin ({SESSION})')
        lv = QVBoxLayout(life)
        lv.addWidget(QLabel(f'Reads {NAME}DmCmd, writes {NAME}WfsRaw and {NAME}SciImg.\n'
                            f'The pipeline\'s SHMs must exist ({NAME}Start, or {NAME}Start --sim).'))
        self.state = QLabel()
        lv.addWidget(self.state)
        row = QHBoxLayout()
        for label, slot in (('START', self.start), ('RESTART', self.restart), ('STOP', self.stop)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            row.addWidget(b)
        lv.addLayout(row)
        self.atStart = QCheckBox('turbulence on at START (--atm)')
        lv.addWidget(self.atStart)
        lay.addWidget(life)

        # turbulence, live
        self.live = QGroupBox('Turbulence (live while running)')
        form = QFormLayout(self.live)
        self.atm = QCheckBox('on')
        self.atm.toggled.connect(lambda on: self.write(ATM, 1 if on else 0, np.uint32))
        form.addRow('atmosphere', self.atm)
        self.r0 = QDoubleSpinBox()
        self.r0.setRange(0.01, 2.0)
        self.r0.setDecimals(3)
        self.r0.setSingleStep(0.01)
        self.r0.setSuffix(' m')
        self.r0.valueChanged.connect(self.set_r0)
        form.addRow('r0 @ 500 nm', self.r0)
        self.seeing = QLabel('--')
        form.addRow('  -> seeing', self.seeing)
        self.wind = QDoubleSpinBox()
        self.wind.setRange(0.1, 100.0)
        self.wind.setDecimals(1)
        self.wind.setSuffix(' m/s')
        self.wind.valueChanged.connect(lambda v: self.write(WIND, v, np.float32))
        form.addRow('wind speed', self.wind)
        screen = QPushButton('New phase screen')
        screen.clicked.connect(self.new_screen)
        form.addRow('', screen)
        lay.addWidget(self.live)

        self.status = QLabel('ready')
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        lay.addStretch()

        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh(first=True)

    # --- life ------------------------------------------------------------------------
    def run(self, cmd):
        r = subprocess.run(cmd, capture_output=True, text=True)
        out = (r.stdout + r.stderr).strip().splitlines()
        self.status.setText(out[-1] if out else ('done' if r.returncode == 0 else f'exit {r.returncode}'))
        QtCore.QTimer.singleShot(1500, lambda: self.refresh(first=True))

    def start(self):
        self.run([f'{NAME}TwinStart'] + (['--atm'] if self.atStart.isChecked() else []))

    def stop(self):
        self.run([f'{NAME}TwinStop'])

    def restart(self):
        subprocess.run([f'{NAME}TwinStop'], capture_output=True)
        self.start()

    # --- live controls ---------------------------------------------------------------
    def shm(self, path):
        """The open handle on path, kept between refreshes; None while the SHM is not
        there (dao.shm_info reads its header without opening it). The twin recreates
        these SHMs at each start: a new file, a new handle."""
        info = dao.shm_info(path)
        if info is None:
            self._shms.pop(path, None)
            return None
        created, h = self._shms.get(path, (None, None))
        if h is None or created != info['creation_time']:
            try:
                h = dao.shm(path)
            except Exception:                         # noqa: BLE001
                return None
            self._shms[path] = (info['creation_time'], h)
        return h

    def value(self, path):
        h = self.shm(path)
        try:
            return float(np.asarray(h.get_data()).ravel()[0]) if h is not None else None
        except Exception:                             # noqa: BLE001
            return None

    def write(self, path, v, dtype):
        if self._loading:
            return
        h = self.shm(path)
        if h is None:
            self.status.setText(f'{os.path.basename(path)}: not there (the twin not running?)')
            return
        try:
            h.set_data(np.array([[v]], dtype=dtype))
        except Exception as e:                        # noqa: BLE001
            self.status.setText(f'{os.path.basename(path)}: {e}')

    def set_r0(self, v):
        self.seeing.setText(f'{seeing(v):.2f} arcsec')
        self.write(R0, v, np.float32)

    def new_screen(self):
        seed = self.value(SEED)
        if seed is not None:
            self.write(SEED, int(seed) + 1, np.uint32)
            self.status.setText(f'new phase screen (seed {int(seed) + 1})')

    _loading = False

    def refresh(self, first=False):
        """The twin's state; the live controls from its SHMs (once they exist)."""
        now = time.monotonic()
        if first or now - self._runningAt >= RUNNING_EVERY:     # tmux: not at every tick
            self._running, self._runningAt = running(), now
        on = self._running
        self.state.setText('<span style="color:#3fae63">● running</span>' if on
                           else '<span style="color:#777">● stopped</span>')
        have = all(dao.shm_info(p) is not None for p in (ATM, R0, WIND, SEED))
        self.live.setEnabled(on and have)
        if have and (first or not self.live.isEnabled() or not self.isActiveWindow()):
            self._loading = True                      # show the SHMs' values, write nothing
            a, r, w = self.value(ATM), self.value(R0), self.value(WIND)
            if a is not None:
                self.atm.setChecked(bool(a))
            if r:
                self.r0.setValue(r)
                self.seeing.setText(f'{seeing(r):.2f} arcsec')
            if w:
                self.wind.setValue(w)
            self._loading = False


EXAMPLES = """examples:
  __NAME__TwinCtrl.py             the twin panel (pipeline SHMs created: __NAME__Start --sim)
  __NAME__TwinSetAtm.py on        the same from the command line: turbulence on
"""


def main():
    argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    app = QApplication(sys.argv[:1])
    if set_dao_icon:
        set_dao_icon(app)
    win = TwinCtrl()
    win.resize(400, 430)
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
