#!/usr/bin/env python3
"""
__NAME__Ctrl.py — control panel for the __NAME__ pipeline.

Thin wrapper: the reusable widgets (PgImageWidget / PgModesWidget / ...) and the
window layout (daoAoCtrl.ui) live in daoTools; this file only wires the widgets
to the __NAME__ shared-memory segments and the generic __NAME__* apps.
"""
import argparse
import os
import shlex
import signal
import subprocess
import sys
import time
from collections import deque

import dao
import numpy as np
import pyqtgraph as pg
from PyQt5 import QtCore
from PyQt5.QtWidgets import QApplication, QVBoxLayout
from PyQt5.QtCore import QThreadPool
from PyQt5.uic import loadUiType

from daoAoWidgets import PgImageWidget, PgModesWidget, ShOverlay, SubprocessWorker, dao_logo, set_dao_icon

import __NAME__Wfs as wfs
from __NAME__Paths import load_config

pg.setConfigOption('background', '#1e1e1e')
pg.setConfigOption('foreground', '#cccccc')

NAME = '__NAME__'
DAOROOT = os.getenv('DAOROOT', '')

EXAMPLES = """examples:
  __NAME__Ctrl.py                 the control panel (the pipeline started: __NAME__Start)
  __NAME__Start --gui             start the pipeline and open this panel
"""
if __name__ == '__main__':                               # -h before the window layout is looked for
    argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()

for _p in (os.path.join(DAOROOT, 'data', 'daoAoCtrl.ui'),
           os.path.join(os.path.dirname(os.path.realpath(__file__)), 'daoAoCtrl.ui')):
    if os.path.exists(_p):
        Ui_MainWindow, QMainWindow = loadUiType(_p)
        break
else:
    sys.exit('error: daoAoCtrl.ui not found (install daoTools)')


def _shm(path, default=None):
    """Open a SHM; None when it is missing or not ready.

    With default: created from it when missing, not ready, or of another shape or
    dtype (dao.shm_info reads the header without opening the SHM).
    """
    info = dao.shm_info(path)
    try:
        if default is None:
            return dao.shm(path) if info is not None else None
        if (info is not None and tuple(info['shape']) == default.shape
                and np.dtype(info['dtype']) == default.dtype):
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
            QCheckBox::indicator { width:13px; height:13px; border:1px solid #888888;
                                   background-color:#2a2a2a; border-radius:2px; }
            QCheckBox::indicator:hover { border-color:#bbbbbb; }
            QCheckBox::indicator:checked { background-color:#3fae63; border-color:#3fae63; }
            QCheckBox::indicator:disabled { border-color:#555555; background-color:#262626; }
            QCheckBox:disabled, QLabel:disabled { color:#666666; }
            QPushButton:disabled { color:#666666; border-color:#444444; background-color:#2a2a2a; }
            QDoubleSpinBox:disabled, QSpinBox:disabled { color:#666666; border-color:#444444;
                                                         background-color:#2a2a2a; }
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
        logo = dao_logo(180)                                 # white, on the dark theme
        if logo is not None:
            self.label_6.setPixmap(logo)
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
        # the actuator map is static (its SHM is recreated with the same content): the
        # mask once, not at each refresh
        self.dmMask = (self.map.get_data() == 1) if self.map else None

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
        self.canvas.roi_cb.setVisible(False)             # keep it simple: the image as it is
        lay = QVBoxLayout(); lay.setContentsMargins(0, 0, 0, 0); lay.addWidget(self.canvas)
        self.imageView.setLayout(lay)
        # Shack-Hartmann: boxes, centres, reference spots, centroids, slopes; pyramid: the
        # valid pixels' contour (Pup, Illum); no ROI rearrangement: the image as it is
        self.sh = None
        if wfs.TYPE == 'shack_hartmann':
            self.wfsPup = self.wfsIllum = None          # the boxes are drawn by the overlay
            self.canvas.pup_cb.setVisible(False)
            self.canvas.illum_cb.setVisible(False)
            centres = _shm(f'/tmp/{NAME}WfsSubApCentre.im.shm')
            self.shRef = _shm(f'/tmp/{NAME}WfsRef.im.shm')
            self.shSignal = _shm(f'/tmp/{NAME}WfsSignal.im.shm')
            if centres is not None:
                self.sh = ShOverlay(self.canvas, centres.get_data(), wfs.box_size(load_config()))
                lay.addWidget(self.sh.controls())
        if self.wfsPup is not None:
            try:
                self.canvas.set_pupil(self.wfsPup.get_data())
            except Exception as e:
                print(f'pupil overlay: {e}')
        if self.wfsIllum is not None:
            try:
                self.canvas.set_illum(self.wfsIllum.get_data())
            except Exception as e:
                print(f'illum overlay: {e}')
        # pyramid without pupil geometry (wfs.pupilDiameter): Pup is the whole frame, no contour
        if self.wfsPup is not None and np.all(np.asarray(self.wfsPup.get_data()) > 0):
            for cb in (self.canvas.pup_cb, self.canvas.illum_cb):
                cb.setChecked(False)
                cb.setEnabled(False)
                cb.setToolTip(f'Pup is the whole frame: set wfs.pupilDiameter in the configuration, '
                              f'or measure it ({NAME}ValidPix.py --pup, then {NAME}Start)')

        # --- PSF ---
        self.canvasPsf = None
        if self.shmPsf is not None:
            self.canvasPsf = PgImageWidget(self.shmPsf.get_data(), cmap='hot')
            self.canvasPsf.pup_cb.setVisible(False)
            self.canvasPsf.illum_cb.setVisible(False)
            self.canvasPsf.roi_cb.setVisible(False)
            self.canvasPsf.scale_combo.setCurrentText('Log')   # the PSF's halo and wings: log by default
            layP = QVBoxLayout(); layP.setContentsMargins(0, 0, 0, 0)
            layP.addWidget(self.canvasPsf); self.psfView.setLayout(layP)

        # --- modes ---
        self.modesWidget = PgModesWidget(n_modes=n_modes)
        layM = QVBoxLayout(); layM.setContentsMargins(0, 0, 0, 0)
        layM.addWidget(self.modesWidget); self.modesView.setLayout(layM)

        self.imCnt1 = self.shmim.get_counter()
        self.freqHistory = deque(maxlen=50)
        self.t1 = time.time()
        # what each view last showed (the SHMs' counters, get_counter() is cheap): a view
        # is read and drawn again only when one of them moved. The overlays set above
        # count as shown.
        self._seen = {}
        for key, s in (('pup', self.wfsPup), ('illum', self.wfsIllum)):
            if s is not None:
                self._seen[key] = (s.get_counter(),)
        self._loopClosed = None

        # 10 Hz: enough for the eye, light on the machine of the real-time loop
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.Update)

        # --- wiring (buttons -> generic pipeline apps, via a worker thread) ---
        self.acqBgButton.clicked.connect(
            lambda: self._run([f'{NAME}TakeBg.py', 'wfs', str(self.nbFrameBgBox.value())]))
        self.resetBgButton.clicked.connect(self.resetBg)

        self.sciAcqBgButton.clicked.connect(
            lambda: self._run([f'{NAME}TakeBg.py', 'sci', str(self.sciNbFrameBgBox.value())]))
        self.sciResetBgButton.clicked.connect(self.resetSciBg)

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

        self.takeRefButton.clicked.connect(lambda: self._run([f'{NAME}Ref.py', 'set']))
        self.resetRefButton.clicked.connect(lambda: self._run([f'{NAME}Ref.py', 'reset']))
        self.saveRefButton.clicked.connect(lambda: self._run([f'{NAME}Ref.py', 'save']))
        self.loadRefButton.clicked.connect(lambda: self._run([f'{NAME}Ref.py', 'load']))
        # what the reference is: the slopes for a Shack-Hartmann, a frame for a pyramid
        what = ('reference slopes (WfsRef: x, y of each sub-aperture, subtracted by the centroider)'
                if wfs.TYPE == 'shack_hartmann' else 'reference frame (WfsRef, subtracted by the normalisation)')
        self.takeRefButton.setToolTip(
            f'{NAME}Ref.py set: ' + ('the mean of 50 frames of slopes added to the reference slopes'
                                     if wfs.TYPE == 'shack_hartmann' else
                                     'the reference frame = the mean of 50 frames minus the background')
            + ', so the current wavefront gives 0; saved')
        self.resetRefButton.setToolTip(f'{NAME}Ref.py reset: zero {what}')
        self.saveRefButton.setToolTip(f'{NAME}Ref.py save: the {what} to $DAODATA/calibration')
        self.loadRefButton.setToolTip(f'{NAME}Ref.py load: the saved {what}')

        self.dmDispButton.clicked.connect(lambda: subprocess.Popen(
            ['daoDmDisp6.py', '-s', f'{NAME}DmCmd', '-m', f'{NAME}DmMap']))
        self.dmCtrlButton.clicked.connect(lambda: subprocess.Popen([f'{NAME}DmCtrl.py']))

        self._read_status()

        # the cameras: the background here, the rest in each camera's own GUI (cameras.wfs.ctrl,
        # cameras.sci.ctrl of the configuration), opened by one button: greyed without one, and
        # in simulation (the twin ignores the cameras)
        cams = (load_config().get('cameras') or {})
        self.camButtons = {}
        for cam, b in (('wfs', self.wfsCamButton), ('sci', self.sciCamButton)):
            cmd = ((cams.get(cam) or {}).get('ctrl') or '').strip()
            b.clicked.connect(lambda _=False, c=cmd: subprocess.Popen(shlex.split(c), start_new_session=True))
            self.camButtons[cam] = (b, cmd)
        self.simTimer = QtCore.QTimer(self)
        self.simTimer.timeout.connect(self._sim_mode)
        self.simTimer.start(2000)
        self._sim_mode()

    def _sim_mode(self):
        """The camera buttons: greyed without a camera GUI, or while the twin runs."""
        sim = subprocess.run(['tmux', 'has-session', '-t', f'={NAME}Twin'], capture_output=True).returncode == 0
        for cam, (b, cmd) in self.camButtons.items():
            b.setEnabled(bool(cmd) and not sim)
            b.setToolTip(f'simulation: the twin ignores the {cam} camera' if sim and cmd else
                         cmd if cmd else f'no camera GUI: set cameras.{cam}.ctrl in $DAODATA/config/{NAME}.yaml')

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

    def _changed(self, key, *state):
        """True when state (counters, check boxes) differs from the last call for key."""
        if self._seen.get(key) == state:
            return False
        self._seen[key] = state
        return True

    def _new(self, key, shm):
        """True when shm was written since the last call for key."""
        return shm is not None and self._changed(key, shm.get_counter())

    @QtCore.pyqtSlot()
    def Update(self):
        cnt2 = self.shmim.get_counter()
        useBg = bool(self.bgCheckBox.isChecked() and self.shmBg)
        if self._changed('wfs', cnt2, useBg, self.shmBg.get_counter() if useBg else None):
            im = self.shmim.get_data().astype(np.float32)
            if useBg:
                im = im - self.shmBg.get_data().reshape(im.shape)
            self.canvas.update_image(im)
        if (self.sh is not None and self.shRef is not None and self.shSignal is not None
                and self._changed('sh', self.shRef.get_counter(), self.shSignal.get_counter())):
            self.sh.update(self.shRef.get_data(), self.shSignal.get_data())
        if self._new('pup', self.wfsPup):
            try:
                self.canvas.update_pupil(self.wfsPup.get_data())
            except Exception:
                pass
        if self._new('illum', self.wfsIllum):
            try:
                self.canvas.update_illum(self.wfsIllum.get_data())
            except Exception:
                pass

        if self.shmPsf is not None and self.canvasPsf is not None:
            useBgSci = bool(self.bgPSFCheckBox.isChecked() and self.shmBgSci)
            if self._changed('psf', self.shmPsf.get_counter(), useBgSci,
                             self.shmBgSci.get_counter() if useBgSci else None):
                psf = self.shmPsf.get_data()
                if useBgSci:
                    psf = psf - self.shmBgSci.get_data().reshape(psf.shape)
                self.canvasPsf.update_image(psf)

        if self.dmM is not None and self._new('dm', self.shmdm):
            self.dmM[self.dmMask] = self.shmdm.get_data()[:, 0]
            self.img.setImage(self.dmM)
            self.dmMinLabel.setText(f'{np.min(self.dmM):.4f}')
            self.dmMaxLabel.setText(f'{np.max(self.dmM):.4f}')

        if self._new('modes', self.shmModes):
            try:
                self.modesWidget.update_modes(self.shmModes.get_data())
            except Exception:
                pass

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

        if self._new('bgP', self.shmBgP):
            self.progressBgBar.setValue(int(self.shmBgP.get_data()[0, 0]))
        if self._new('bgPSci', self.shmBgPSci):
            self.sciProgressBgBar.setValue(int(self.shmBgPSci.get_data()[0, 0]))
        if self._new('leak', self.shmLpLeak):
            self.lpLeakStatusLabel.setText(f'{self.shmLpLeak.get_data()[0, 0]:.4g}')
        if self._new('gain', self.shmLpGain):
            self.lpGainStatusLabel.setText(f'{self.shmLpGain.get_data()[0, 0]:.4g}')

        if self.shmLoopEnable is None or self._new('loop', self.shmLoopEnable):
            closed = bool(self.shmLoopEnable and
                          np.asarray(self.shmLoopEnable.get_data()).ravel()[0])
            if closed != self._loopClosed:            # restyled only when it changes
                self._loopClosed = closed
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
    set_dao_icon(app)
    signal.signal(signal.SIGINT, lambda *a: app.quit())
    t = QtCore.QTimer(); t.timeout.connect(lambda: None); t.start(200)
    win = CtrlApp()
    win.setWindowTitle(f'{NAME} Control')
    win.show()
    win.Start()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
