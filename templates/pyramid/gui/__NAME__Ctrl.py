#!/usr/bin/env python3
"""
__NAME__Ctrl.py — control panel for the __NAME__ pipeline.

Thin wrapper: the reusable widgets (PgImageWidget / PgModesWidget / ...) and the
window layout (daoAoCtrl.ui) live in daoTools; this file only wires the widgets
to the __NAME__ shared-memory segments and the generic __NAME__* apps.
"""
import os
import signal
import subprocess
import sys
import time
from collections import deque

import dao
import numpy as np
import pyqtgraph as pg
from PyQt5 import QtCore
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import QApplication, QVBoxLayout
from PyQt5.QtCore import QThreadPool
from PyQt5.uic import loadUiType

from daoAoWidgets import PgImageWidget, PgModesWidget, SubprocessWorker

pg.setConfigOption('background', '#1e1e1e')
pg.setConfigOption('foreground', '#cccccc')

NAME = '__NAME__'
DAODATA = os.getenv('DAODATA', os.getcwd())
DAOROOT = os.getenv('DAOROOT', '')

for _p in (os.path.join(DAOROOT, 'data', 'daoAoCtrl.ui'),
           os.path.join(os.path.dirname(os.path.realpath(__file__)), 'daoAoCtrl.ui')):
    if os.path.exists(_p):
        Ui_MainWindow, QMainWindow = loadUiType(_p)
        break
else:
    sys.exit('error: daoAoCtrl.ui not found (install daoTools)')


def _shm(path, default=None):
    """Open a SHM; None when it is missing, or created from default when given."""
    try:
        if os.path.exists(path) or default is None:
            return dao.shm(path)
        return dao.shm(path, default)
    except Exception:
        return None


class CtrlApp(QMainWindow, Ui_MainWindow):
    def __init__(self):
        super().__init__()
        self.setupUi(self)
        self.setStyleSheet("""
            QMainWindow, QWidget { background-color:#1e1e1e; color:#cccccc; }
            QPushButton { background-color:#3a3a3a; color:#cccccc; border:1px solid #555;
                          padding:4px 8px; border-radius:3px; }
            QPushButton:hover { background-color:#4a4a4a; }
            QPushButton:pressed, QPushButton:checked { background-color:#555; }
            QCheckBox, QLabel { color:#cccccc; }
            QDoubleSpinBox, QSpinBox, QComboBox { background-color:#3a3a3a; color:#cccccc;
                                                 border:1px solid #555; }
            QProgressBar { background-color:#3a3a3a; color:#cccccc; border:1px solid #555; }
            QProgressBar::chunk { background-color:#4a9eff; }
            QFrame#frame, QFrame#lpFrame, QFrame#dmFrame, QFrame#modesPanel,
            QFrame#reconPanel, QFrame#pwfsPanel, QFrame#sciPanel, QFrame#sciCtrlFrame {
                border:1px solid #2dd4bf; border-radius:8px; }
            QLabel#freqLabel_3, QLabel#freqLabel_5, QLabel#freqLabel_6,
            QLabel#label_8, QLabel#pwfsLabel, QLabel#sciLabel,
            QLabel#pwfsLabel_2, QLabel#sciCtrlLabel {
                color:#2dd4bf; font-weight:bold; }
        """)

        self.threadpool = QThreadPool()

        # --- DAO logo, centred, big ---
        logo = os.path.join(DAOROOT, 'data', 'daoLogo.png')
        if os.path.exists(logo):
            self.label_6.setPixmap(QPixmap(logo).scaledToHeight(180, QtCore.Qt.SmoothTransformation))
        self.label_6.setAlignment(QtCore.Qt.AlignCenter)

        # --- SHM ---
        self.shmim = _shm(f'/tmp/{NAME}WfsRaw.im.shm')
        self.shmBg = _shm(f'/tmp/{NAME}WfsBg.im.shm')
        self.shmRef = _shm(f'/tmp/{NAME}WfsRef.im.shm')
        self.shmBgP = _shm(f'/tmp/{NAME}WfsBgPercent.im.shm', np.zeros((1, 1), np.uint32))
        self.shmBgSci = _shm(f'/tmp/{NAME}SciBg.im.shm')
        self.shmBgPSci = _shm(f'/tmp/{NAME}SciBgPercent.im.shm', np.zeros((1, 1), np.uint32))
        self.shmLpLeak = _shm(f'/tmp/{NAME}LoopLeak.im.shm')
        self.shmLpGain = _shm(f'/tmp/{NAME}LoopGain.im.shm')
        self.shmLoopEnable = _shm(f'/tmp/{NAME}LoopEnable.im.shm')
        self.shmdm = _shm(f'/tmp/{NAME}DmCmd.im.shm')
        self.shmFlat = _shm(f'/tmp/{NAME}DmCmd02.im.shm')
        self.map = _shm(f'/tmp/{NAME}DmMap.im.shm')
        self.dmM = np.copy(self.map.get_data()).astype(np.float32) if self.map else None

        self.shmPsf = _shm(f'/tmp/{NAME}SciImg.im.shm')
        self.sciImCnt1 = self.shmPsf.get_counter() if self.shmPsf else None
        self.sciFreqHistory = deque(maxlen=50)

        self.wfsPup = _shm(f'/tmp/{NAME}WfsValidPix.im.shm')
        self.wfsIllum = _shm(f'/tmp/{NAME}WfsIllumPix.im.shm')

        self.shmModes = _shm(f'/tmp/{NAME}Modes.im.shm')
        n_modes = int(self.shmModes.get_data().flatten().shape[0]) if self.shmModes else 20

        # --- DM view ---
        self.vb = pg.ViewBox(); self.dmView.setCentralItem(self.vb)
        self.img = pg.ImageItem(border=None); self.vb.addItem(self.img)
        self.vb.setAspectLocked(True)
        if self.dmM is not None:
            self.img.setImage(self.dmM)

        # --- WFS image ---
        im = self.shmim.get_data().astype(np.float32)
        self.imageSizeX, self.imageSizeY = im.shape
        self.canvas = PgImageWidget(im, cmap='hot')
        lay = QVBoxLayout(); lay.setContentsMargins(0, 0, 0, 0); lay.addWidget(self.canvas)
        self.imageView.setLayout(lay)
        if self.wfsPup is not None:
            try:
                self.canvas.set_pupil(self.wfsPup.get_data())
                if self.canvas.roi_cb.isEnabled():
                    self.canvas.roi_cb.setChecked(True)
            except Exception as e:
                print(f'pupil overlay: {e}')
        if self.wfsIllum is not None:
            try:
                self.canvas.set_illum(self.wfsIllum.get_data())
            except Exception as e:
                print(f'illum overlay: {e}')

        # --- PSF ---
        self.canvasPsf = None
        if self.shmPsf is not None:
            self.canvasPsf = PgImageWidget(self.shmPsf.get_data(), cmap='hot')
            self.canvasPsf.pup_cb.setVisible(False)
            self.canvasPsf.illum_cb.setVisible(False)
            layP = QVBoxLayout(); layP.setContentsMargins(0, 0, 0, 0)
            layP.addWidget(self.canvasPsf); self.psfView.setLayout(layP)

        # --- modes ---
        self.modesWidget = PgModesWidget(n_modes=n_modes)
        layM = QVBoxLayout(); layM.setContentsMargins(0, 0, 0, 0)
        layM.addWidget(self.modesWidget); self.modesView.setLayout(layM)

        self.imCnt1 = self.shmim.get_counter()
        self.freqHistory = deque(maxlen=50)
        self.t1 = time.time()

        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self.Update)

        # --- wiring (buttons -> generic pipeline apps, via a worker thread) ---
        self.acqBgButton.clicked.connect(
            lambda: self._run([f'{NAME}TakeBg.py', 'wfs', str(self.nbFrameBgBox.value())]))
        self.resetBgButton.clicked.connect(self.resetBg)
        self.setFpsDitButton.clicked.connect(
            lambda: self._run([f'{NAME}SetCam.py', 'wfs', 'fps', str(self.camFpsBox.value())]))
        self.setGainButton.clicked.connect(
            lambda: self._run([f'{NAME}SetCam.py', 'wfs', 'gain', str(self.camGainBox.value())]))
        self.setPgaGainButton.clicked.connect(
            lambda: self._run([f'{NAME}SetCam.py', 'wfs', 'pgagain', str(self.camPgaGainBox.value())]))
        self.hcgCheckBox.stateChanged.connect(
            lambda c: self._run([f'{NAME}SetCam.py', 'wfs', 'hcg', '1' if c else '0']))

        self.sciAcqBgButton.clicked.connect(
            lambda: self._run([f'{NAME}TakeBg.py', 'sci', str(self.sciNbFrameBgBox.value())]))
        self.sciResetBgButton.clicked.connect(self.resetSciBg)
        self.sciSetFpsDitButton.clicked.connect(
            lambda: self._run([f'{NAME}SetCam.py', 'sci', 'fps', str(self.sciCamFpsBox.value())]))
        self.sciSetGainButton.clicked.connect(
            lambda: self._run([f'{NAME}SetCam.py', 'sci', 'gain', str(self.sciCamGainBox.value())]))
        self.sciSetPgaGainButton.clicked.connect(
            lambda: self._run([f'{NAME}SetCam.py', 'sci', 'pgagain', str(self.sciCamPgaGainBox.value())]))
        self.sciHcgCheckBox.stateChanged.connect(
            lambda c: self._run([f'{NAME}SetCam.py', 'sci', 'hcg', '1' if c else '0']))

        self.lpLeakButton.clicked.connect(self.updateLpLeak)
        self.lpGainButton.clicked.connect(self.updateLpGain)
        self.lpLeakBox.valueChanged.connect(self.updateLpLeak)
        self.lpGainBox.valueChanged.connect(self.updateLpGain)

        self.closeLoopButton.clicked.connect(self.closeLoop)
        self.openLoopButton.clicked.connect(self.openLoop)

        self.saveFlatButton.clicked.connect(lambda: self._run([f'{NAME}Flat.py', 'save']))
        self.loadFlatButton.clicked.connect(lambda: self._run([f'{NAME}Flat.py', 'load']))
        self.resetFlatButton.clicked.connect(lambda: self._run([f'{NAME}Flat.py', 'reset']))

        self.calibrateButton.clicked.connect(
            lambda: subprocess.Popen([f'{NAME}CalibrateCtrl.py']))
        self.openTelemetryButton.clicked.connect(
            lambda: subprocess.Popen(['daoShmViewer.py']))

        self.takeRefButton.clicked.connect(lambda: self._run([f'{NAME}Ref.py', 'set']))
        self.resetRefButton.clicked.connect(lambda: self._run([f'{NAME}Ref.py', 'reset']))
        self.saveRefButton.clicked.connect(lambda: self._run([f'{NAME}Ref.py', 'save']))
        self.loadRefButton.clicked.connect(lambda: self._run([f'{NAME}Ref.py', 'load']))

        self.dmDispButton.clicked.connect(lambda: subprocess.Popen(
            ['daoDmDisp6.py', '-s', f'{NAME}DmCmd', '-m', f'{NAME}DmMap']))
        self.dmCtrlButton.clicked.connect(lambda: subprocess.Popen([f'{NAME}DmCtrl.py']))

        self._read_status()

    def _run(self, cmd):
        w = SubprocessWorker(cmd)
        w.signals.finished.connect(lambda o: self.logBgLabel.setText(o.strip().split(chr(10))[-1] or 'done'))
        w.signals.error.connect(lambda e: self.logBgLabel.setText('ERR: ' + e.strip()))
        self.threadpool.start(w)

    # --- lifecycle ---
    def Start(self):
        self.timer.start()

    def Stop(self):
        self.timer.stop()

    # --- helpers ---
    def _read_status(self):
        if self.shmLpGain:
            self.lpGainBox.blockSignals(True)
            self.lpGainBox.setValue(float(np.asarray(self.shmLpGain.get_data()).ravel()[0]))
            self.lpGainBox.blockSignals(False)
        if self.shmLpLeak:
            self.lpLeakBox.blockSignals(True)
            self.lpLeakBox.setValue(float(np.asarray(self.shmLpLeak.get_data()).ravel()[0]))
            self.lpLeakBox.blockSignals(False)

    @QtCore.pyqtSlot()
    def Update(self):
        im = self.shmim.get_data().astype(np.float32)
        if self.bgCheckBox.isChecked() and self.shmBg:
            im = im - self.shmBg.get_data().reshape(im.shape)
        self.canvas.update_image(im)
        if self.wfsPup is not None:
            try:
                self.canvas.update_pupil(self.wfsPup.get_data())
            except Exception:
                pass
        if self.wfsIllum is not None:
            try:
                self.canvas.update_illum(self.wfsIllum.get_data())
            except Exception:
                pass

        if self.shmPsf is not None and self.canvasPsf is not None:
            psf = self.shmPsf.get_data()
            if self.bgPSFCheckBox.isChecked() and self.shmBgSci:
                psf = psf - self.shmBgSci.get_data().reshape(psf.shape)
            self.canvasPsf.update_image(psf)

        if self.dmM is not None and self.shmdm is not None:
            self.dmM[self.map.get_data() == 1] = self.shmdm.get_data()[:, 0]
            self.img.setImage(self.dmM)
            self.dmMinLabel.setText(f'{np.min(self.dmM):.4f}')
            self.dmMaxLabel.setText(f'{np.max(self.dmM):.4f}')

        if self.shmModes is not None:
            try:
                self.modesWidget.update_modes(self.shmModes.get_data())
            except Exception:
                pass

        cnt2 = self.shmim.get_counter()
        t2 = time.time(); elapsed = max(t2 - self.t1, 1e-6)
        self.freqHistory.append((cnt2 - self.imCnt1) / elapsed)
        self.freqLabel.setText(f'{sum(self.freqHistory) / len(self.freqHistory):.2f} Hz')
        if self.shmPsf is not None:
            s2 = self.shmPsf.get_counter()
            self.sciFreqHistory.append((s2 - self.sciImCnt1) / elapsed)
            self.sciFreqLabel.setText(
                f'{sum(self.sciFreqHistory) / len(self.sciFreqHistory):.2f} Hz')
            self.sciImCnt1 = s2
        self.t1 = t2
        self.imCnt1 = cnt2

        if self.shmBgP:
            self.progressBgBar.setValue(int(self.shmBgP.get_data()[0, 0]))
        if self.shmBgPSci:
            self.sciProgressBgBar.setValue(int(self.shmBgPSci.get_data()[0, 0]))
        if self.shmLpLeak:
            self.lpLeakStatusLabel.setText(f'{self.shmLpLeak.get_data()[0, 0]:.4g}')
        if self.shmLpGain:
            self.lpGainStatusLabel.setText(f'{self.shmLpGain.get_data()[0, 0]:.4g}')

        closed = bool(self.shmLoopEnable and
                      np.asarray(self.shmLoopEnable.get_data()).ravel()[0])
        self.loopStatusLabel.setText("CLOSE" if closed else "OPEN")
        self.loopStatusLabel.setStyleSheet(
            "color:#ff4444; font-weight:bold;" if closed else "color:#44dd44; font-weight:bold;")

    # --- loop (via __NAME__CloseLoop.py / __NAME__OpenLoop.py) ---
    def closeLoop(self):
        self.closeLoopButton.setStyleSheet("background-color: green")
        self.openLoopButton.setStyleSheet("")
        self._run([f'{NAME}CloseLoop.py'])

    def openLoop(self):
        self.openLoopButton.setStyleSheet("background-color: green")
        self.closeLoopButton.setStyleSheet("")
        self._run([f'{NAME}OpenLoop.py'])

    def updateLpGain(self, *_):
        self._run([f'{NAME}SetLoopGain.py', str(self.lpGainBox.value())])

    def updateLpLeak(self, *_):
        self._run([f'{NAME}SetLoopLeak.py', str(self.lpLeakBox.value())])

    # --- background reset (accumulate is __NAME__TakeBg.py) ---
    def resetBg(self):
        if self.shmBg:
            self.shmBg.set_data(self.shmBg.get_data() * 0)

    def resetSciBg(self):
        if self.shmBgSci:
            self.shmBgSci.set_data(self.shmBgSci.get_data() * 0)


def main():
    app = QApplication([])
    signal.signal(signal.SIGINT, lambda *a: app.quit())
    t = QtCore.QTimer(); t.timeout.connect(lambda: None); t.start(200)
    win = CtrlApp()
    win.setWindowTitle(f'{NAME} Control')
    win.show()
    win.Start()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
