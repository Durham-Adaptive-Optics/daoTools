#!/usr/bin/env python3
"""
Fast & Furious Control - runs daoFastAndFurious.py's steps and shows the loop

Drives the Fast & Furious focal-plane wavefront sensing (daoFastAndFurious.py): builds
the modal basis, calibrates (PSF centre, camera orientation, basis sign and scale),
runs and stops the loop, with the gain, the leak and the hold applied live through
control SHMs. A session (the output: the correction found, the settings, the basis and
the calibration) can be saved to a file and loaded back to restart quickly. A test
aberration can be put on a spare DM channel through M2A. Shows the
PSF around the calibrated centre, the Strehl proxy of each iteration, the pupil phase
of the correction and its modes.

Each step runs daoFastAndFurious.py as a subprocess, its output in the log. The files
(basis, calibration, final theta) are kept in the work directory. The settings are
remembered between sessions.

Usage: daoFastAndFuriousCtrl.py [options]

Options:
  -i  PSF camera shm (default: /tmp/psf.im.shm)
  -o  output shm: modal channel, DM channel (with M2A) or WFS reference (with IM)
  -z  modes-to-actuator (M2A) matrix shm (default: /tmp/dmM2A.im.shm)
  -m  DM actuator map shm (default: /tmp/dmMap.im.shm)
  -w  work directory (default: $DAODATA/fastAndFurious)
  --light  Light mode (default: dark)

  -h, --help  this help

Options given override the remembered settings. The displays (5 Hz) only read a SHM
when its counter moved.

examples:
  daoFastAndFuriousCtrl.py
  daoFastAndFuriousCtrl.py -i /tmp/sciIm.im.shm -o /tmp/dmCmd06.im.shm -z /tmp/dmM2A.im.shm
  daoFastAndFuriousCtrl.py -i /tmp/psf.im.shm -o /tmp/ffModes.im.shm -w ~/ffRuns --light
"""

import os
import re
import sys
import json
import getopt
import shutil
import signal
import time
import numpy as np
from PyQt5.QtCore import QProcess, QSettings, QTimer, Qt
from PyQt5.QtWidgets import (QApplication, QMainWindow, QWidget, QGroupBox, QFormLayout,
                             QHBoxLayout, QVBoxLayout, QGridLayout, QLineEdit, QPushButton,
                             QDoubleSpinBox, QSpinBox, QCheckBox, QLabel, QPlainTextEdit,
                             QMessageBox, QScrollArea, QSplitter, QFileDialog)
from PyQt5.QtGui import QIcon
import pyqtgraph as pg
import dao
import daoFastAndFuriousLib as ff

ITERATION = re.compile(r'iteration (\d+): Strehl ~ ([-\d.eE+]+)')
CALIB_RESULT = re.compile(r'orientation (\d+), scale (\S+), correlation (\S+), Strehl ~ (\S+)')


def make_stylesheet(light):
    if light:
        return """
            QMainWindow, QWidget { background-color: #f0f0f0; color: #000000; }
            QGroupBox { border: 1px solid #aaa; margin-top: 8px; padding-top: 4px; }
            QGroupBox::title { subcontrol-origin: margin; left: 6px; }
            QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
                background-color: #ffffff; color: #000000; border: 1px solid #aaa; }
            QPushButton {
                background-color: #e0e0e0; color: #000000;
                border: 1px solid #aaa; padding: 3px 6px; border-radius: 3px;
            }
            QPushButton:hover   { background-color: #d0d0d0; }
            QPushButton:pressed { background-color: #bbb; }
            QPushButton:disabled { color: #999; }
        """
    return """
        QMainWindow, QWidget { background-color: #1e1e1e; color: #cccccc; }
        QGroupBox { border: 1px solid #555; margin-top: 8px; padding-top: 4px; }
        QGroupBox::title { subcontrol-origin: margin; left: 6px; }
        QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
            background-color: #2a2a2a; color: #cccccc; border: 1px solid #555; }
        QPushButton {
            background-color: #3a3a3a; color: #cccccc;
            border: 1px solid #555; padding: 3px 6px; border-radius: 3px;
        }
        QPushButton:hover   { background-color: #4a4a4a; }
        QPushButton:pressed { background-color: #555; }
        QPushButton:disabled { color: #666; }
    """


def findApp():
    '''daoFastAndFurious.py: on the PATH, else in $DAOROOT/bin.'''
    app = shutil.which('daoFastAndFurious.py')
    if app is None and os.getenv('DAOROOT'):
        app = os.path.join(os.getenv('DAOROOT'), 'bin', 'daoFastAndFurious.py')
    return app


def defaultWorkDir():
    root = os.getenv('DAODATA') or os.path.expanduser('~/.dao')
    return os.path.join(root, 'fastAndFurious')


# the fields remembered: key -> (default, kind)
FIELDS = {
    'camera':       ('/tmp/psf.im.shm', str),
    'background':   ('', str),
    'output':       ('/tmp/dmCmd06.im.shm', str),
    'm2a':          ('/tmp/dmM2A.im.shm', str),
    'map':          ('/tmp/dmMap.im.shm', str),
    'im':           ('', str),
    'workDir':      (defaultWorkDir(), str),
    'ctrlPrefix':   ('/tmp/ff', str),
    'samp':         (2.0, float),
    'size':         (63, int),
    'frames':       (1, int),
    'delay':        (2, int),
    'settle':       (0.0, float),
    'modes':        (50, int),
    'res':          (128, int),
    'diameter':     (0.0, float),
    'coupling':     (0.3, float),
    'amp':          (0.05, float),
    'calModes':     (20, int),
    'fitSamp':      (False, bool),
    'gain':         (0.3, float),
    'leak':         (0.97, float),
    'iterations':   (0, int),
    'restore':      (False, bool),
    'modesAuto':    (True, bool),
    'modesRange':   (0.1, float),
    'abChannel':    ('/tmp/dmCmd05.im.shm', str),
    'abAmp':        (0.02, float),
    'abSeed':       (0, int),
}

# the work directory's files kept in a session: npz key -> file
SESSION_FILES = {'basisFile': 'ffBasis.npz', 'calibFile': 'ffCalib.npz'}


class Main(QMainWindow):
    def __init__(self, overrides, light):
        super().__init__()
        self.setWindowTitle('Fast & Furious Control')
        self.light = light
        self.settings = QSettings('dao', 'daoFastAndFuriousCtrl')
        self.app = findApp()
        self.proc = None
        self.procKind = None
        self.outBuf = ''
        self.warning = None
        self.calib = None
        self.strehl = []
        self.camShm = None
        self.camName = None
        self.camIno = None
        self.phaseShm = None
        self.phaseName = None
        self.thetaShm = None
        self.thetaName = None
        self.center = None
        self.camCnt = None           # camera counter of the PSF drawn last
        self.psfKey = None           # what else the PSF drawn last depended on
        self.foundCenter = None      # (camera file, ROI shape, time, centre) of findCenter
        self.phaseCnt = None
        self.thetaCnt = None
        self.ctrl = {}

        self.w = {}
        self.buildUi()
        self.loadSettings(overrides)
        self.createControlShms()
        self.refreshFiles()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.updateDisplays)
        self.timer.start(200)

    # ------------------------------------------------------------------ UI
    def field(self, key, minimum=None, maximum=None, decimals=None, step=None):
        default, kind = FIELDS[key]
        if kind is str:
            wdg = QLineEdit()
        elif kind is bool:
            wdg = QCheckBox()
        elif kind is int:
            wdg = QSpinBox()
            wdg.setRange(minimum if minimum is not None else 0,
                         maximum if maximum is not None else 100000)
        else:
            wdg = QDoubleSpinBox()
            wdg.setDecimals(decimals or 3)
            wdg.setRange(minimum if minimum is not None else 0.0,
                         maximum if maximum is not None else 1e6)
            wdg.setSingleStep(step or 0.01)
        self.w[key] = wdg
        return wdg

    def value(self, key):
        wdg, kind = self.w[key], FIELDS[key][1]
        if kind is str:
            return wdg.text().strip()
        if kind is bool:
            return wdg.isChecked()
        return wdg.value()

    def setValue(self, key, v):
        wdg, kind = self.w[key], FIELDS[key][1]
        if kind is str:
            wdg.setText(str(v))
        elif kind is bool:
            wdg.setChecked(v in (True, 'true', '1', 1))
        else:
            wdg.setValue(kind(v))

    def buildUi(self):
        left = QWidget()
        lv = QVBoxLayout(left)

        g = QGroupBox('SHMs')
        f = QFormLayout(g)
        f.addRow('PSF camera', self.field('camera'))
        f.addRow('Background', self.field('background'))
        f.addRow('Output', self.field('output'))
        f.addRow('M2A', self.field('m2a'))
        f.addRow('DM map', self.field('map'))
        f.addRow('IM (WFS ref.)', self.field('im'))
        f.addRow('Control prefix', self.field('ctrlPrefix'))
        f.addRow('Work directory', self.field('workDir'))
        lv.addWidget(g)

        g = QGroupBox('Optics and timing')
        f = QFormLayout(g)
        f.addRow('Pixels per lambda/D', self.field('samp', 0.5, 100, 3, 0.1))
        f.addRow('Crop (odd), px', self.field('size', 9, 1001))
        f.addRow('Frames averaged', self.field('frames', 1, 1000))
        f.addRow('Frames skipped', self.field('delay', 0, 1000))
        f.addRow('Settling time, s', self.field('settle', 0, 10, 2, 0.05))
        f.addRow('Modes', self.field('modes', 1, 10000))
        lv.addWidget(g)

        g = QGroupBox('Basis')
        f = QFormLayout(g)
        f.addRow('Pupil pixels', self.field('res', 16, 1024))
        f.addRow('Diameter, pitches (0: auto)', self.field('diameter', 0, 1000, 2, 0.5))
        f.addRow('Coupling', self.field('coupling', 0.01, 0.99, 2, 0.05))
        self.btnBasis = QPushButton('Build basis')
        self.btnBasis.clicked.connect(self.buildBasis)
        self.lblBasis = QLabel()
        f.addRow(self.btnBasis, self.lblBasis)
        lv.addWidget(g)

        g = QGroupBox('Calibration')
        f = QFormLayout(g)
        f.addRow('Poke amplitude', self.field('amp', 0.0001, 100, 4, 0.01))
        f.addRow('Modes poked', self.field('calModes', 1, 10000))
        f.addRow('Fit the sampling', self.field('fitSamp'))
        self.btnCalib = QPushButton('Calibrate')
        self.btnCalib.clicked.connect(self.calibrate)
        self.lblCalib = QLabel()
        self.lblCalib.setWordWrap(True)
        f.addRow(self.btnCalib, self.lblCalib)
        lv.addWidget(g)

        g = QGroupBox('Loop')
        f = QFormLayout(g)
        f.addRow('Gain', self.field('gain', 0, 2, 3, 0.05))
        f.addRow('Leak', self.field('leak', 0, 1, 3, 0.01))
        f.addRow('Iterations (0: until stop)', self.field('iterations', 0, 1000000))
        f.addRow('Restore output at stop', self.field('restore'))
        self.w['gain'].valueChanged.connect(lambda v: self.writeCtrl('gain', v))
        self.w['leak'].valueChanged.connect(lambda v: self.writeCtrl('leak', v))
        row = QHBoxLayout()
        self.btnStart = QPushButton('Start')
        self.btnStart.clicked.connect(self.startLoop)
        self.btnStop = QPushButton('Stop')
        self.btnStop.clicked.connect(self.stopProcess)
        self.btnHold = QPushButton('Hold')
        self.btnHold.setCheckable(True)
        self.btnHold.toggled.connect(self.hold)
        self.btnZero = QPushButton('Zero output')
        self.btnZero.clicked.connect(self.zeroOutput)
        for b in (self.btnStart, self.btnStop, self.btnHold, self.btnZero):
            row.addWidget(b)
        f.addRow(row)
        row = QHBoxLayout()
        self.btnSaveCmd = QPushButton('Save session')
        self.btnSaveCmd.setToolTip('Save the output SHM (the correction applied), the settings, '
                                   'the basis and the calibration to a file')
        self.btnSaveCmd.clicked.connect(self.saveSession)
        self.btnLoadCmd = QPushButton('Load session')
        self.btnLoadCmd.setToolTip('Restore a saved session: the settings, the basis and the '
                                   'calibration, the command written to the output SHM')
        self.btnLoadCmd.clicked.connect(self.loadSession)
        row.addWidget(self.btnSaveCmd)
        row.addWidget(self.btnLoadCmd)
        f.addRow(row)
        lv.addWidget(g)

        g = QGroupBox('Test aberration (through M2A)')
        f = QFormLayout(g)
        f.addRow('DM channel', self.field('abChannel'))
        f.addRow('Amplitude per mode', self.field('abAmp', 0, 100, 4, 0.005))
        f.addRow('Seed', self.field('abSeed', 0, 1000000))
        row = QHBoxLayout()
        b = QPushButton('Apply')
        b.clicked.connect(self.applyAberration)
        row.addWidget(b)
        b = QPushButton('Clear')
        b.clicked.connect(self.clearAberration)
        row.addWidget(b)
        f.addRow(row)
        lv.addWidget(g)
        lv.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(left)
        scroll.setMinimumWidth(420)

        # displays
        right = QWidget()
        rv = QVBoxLayout(right)
        self.lblStatus = QLabel('idle')
        rv.addWidget(self.lblStatus)
        grid = QGridLayout()
        self.psfView = pg.GraphicsLayoutWidget()
        p = self.psfView.addPlot(title='PSF (log)')
        self.psfPlot = p
        p.setAspectLocked(True)
        p.hideAxis('left'); p.hideAxis('bottom')
        self.psfImg = pg.ImageItem()
        self.psfImg.setColorMap(pg.colormap.get('inferno'))
        p.addItem(self.psfImg)
        self.phaseView = pg.GraphicsLayoutWidget()
        p = self.phaseView.addPlot(title='Correction phase (rad)')
        p.setAspectLocked(True)
        p.hideAxis('left'); p.hideAxis('bottom')
        self.phaseImg = pg.ImageItem()
        self.phaseImg.setColorMap(pg.colormap.get('viridis'))
        p.addItem(self.phaseImg)
        grid.addWidget(self.psfView, 0, 0)
        grid.addWidget(self.phaseView, 0, 1)
        self.strehlPlot = pg.PlotWidget(title='Strehl proxy')
        self.strehlPlot.setLabel('bottom', 'iteration')
        self.strehlPlot.showGrid(x=True, y=True, alpha=0.3)
        self.strehlCurve = self.strehlPlot.plot(pen=pg.mkPen('#4a9eff', width=2), symbol='o',
                                                symbolSize=4)
        grid.addWidget(self.strehlPlot, 1, 0)
        # the correction's modes, below its phase (0-1: tip and tilt, not applied)
        self.modesPlot = pg.PlotWidget(title='Correction modes (0-1: tip/tilt, not applied)')
        self.modesPlot.setLabel('bottom', 'mode')
        self.modesPlot.showGrid(x=False, y=True, alpha=0.3)
        self.modesBars = pg.BarGraphItem(x=[], height=[], width=0.8, brush='#4a9eff')
        self.modesPlot.addItem(self.modesBars)
        self.modesPlot.setMouseEnabled(x=False, y=False)
        self.modesPlot.disableAutoRange()
        # vertical scale symmetric about 0: the largest |mode| (autoscale) or +- a fixed range
        modes = QWidget()
        mv = QVBoxLayout(modes)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.addWidget(self.modesPlot)
        row = QHBoxLayout()
        row.addWidget(QLabel('Autoscale'))
        row.addWidget(self.field('modesAuto'))
        row.addWidget(QLabel('Range +-'))
        row.addWidget(self.field('modesRange', 1e-6, 1e6, 4, 0.01))
        row.addStretch(1)
        mv.addLayout(row)
        self.w['modesAuto'].toggled.connect(lambda on: self.w['modesRange'].setEnabled(not on))
        self.w['modesAuto'].toggled.connect(lambda _: self.scaleModes())
        self.w['modesRange'].valueChanged.connect(lambda _: self.scaleModes())
        self.theta = np.zeros(0)
        grid.addWidget(modes, 1, 1)
        rv.addLayout(grid, 3)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        rv.addWidget(self.log, 1)

        split = QSplitter(Qt.Horizontal)
        split.addWidget(scroll)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        self.setCentralWidget(split)
        self.resize(1400, 900)
        self.setBusy(None)

    # ------------------------------------------------------------ settings
    def loadSettings(self, overrides):
        for key, (default, _) in FIELDS.items():
            self.setValue(key, self.settings.value(key, default))
        for key, v in overrides.items():
            self.setValue(key, v)

    def saveSettings(self):
        for key in FIELDS:
            self.settings.setValue(key, self.value(key))

    def path(self, name):
        return os.path.join(self.value('workDir'), name)

    def refreshFiles(self):
        basis, calib = self.path('ffBasis.npz'), self.path('ffCalib.npz')
        if os.path.exists(basis):
            with np.load(basis) as d:
                self.lblBasis.setText(f'{d["basis"].shape[0]} modes, {d["pupil"].shape[0]} px pupil')
        else:
            self.lblBasis.setText('no basis yet')
        self.center = None
        self.calib = None
        if os.path.exists(calib):
            with np.load(calib) as d:
                self.calib = {k: d[k].tolist() for k in d}
            c = self.calib
            self.center = tuple(int(v) for v in c['center'])
            self.lblCalib.setText(f'centre {self.center}, orientation {int(c["orientation"])}, '
                                  f'scale {c["scale"]:.4g}, correlation {c["correlation"]:.3f}, '
                                  f'{c["samp"]:.3g} px per lambda/D, crop {int(c["size"])}')
            bad = c['correlation'] < 0.3
            self.lblCalib.setStyleSheet('color: #ff5050;' if bad else '')
        else:
            self.lblCalib.setText('not calibrated')
            self.lblCalib.setStyleSheet('')

    # -------------------------------------------------------- control SHMs
    def createControlShms(self):
        prefix = self.value('ctrlPrefix')
        values = {'gain': self.value('gain'), 'leak': self.value('leak'), 'enable': 1.0}
        for key, v in values.items():
            name = f'{prefix}{key.capitalize()}.im.shm'
            try:
                self.ctrl[key] = (name, dao.shm(name, np.array([[v]], dtype=np.float32)))
            except Exception as e:
                self.append(f'cannot create {name}: {e}')

    def writeCtrl(self, key, v):
        if key in self.ctrl:
            self.ctrl[key][1].set_data(np.array([[v]], dtype=np.float32))

    def hold(self, on):
        self.writeCtrl('enable', 0.0 if on else 1.0)
        self.btnHold.setText('Resume' if on else 'Hold')

    # ----------------------------------------------------------- processes
    def common(self):
        args = ['-i', self.value('camera'), '-B', self.path('ffBasis.npz'),
                '-M', str(self.value('modes')), '-q', str(self.value('samp')),
                '-N', str(self.value('size')), '-n', str(self.value('frames')),
                '-d', str(self.value('delay')), '-o', self.value('output')]
        if self.value('settle') > 0:
            args += ['--settle', str(self.value('settle'))]
        for opt, key in (('-b', 'background'), ('-z', 'm2a'), ('-I', 'im')):
            if self.value(key):
                args += [opt, self.value(key)]
        return args

    def missingShms(self, keys):
        '''The SHM fields among keys whose file does not exist; warns about them.'''
        missing = [f'{key}: {self.value(key)}' for key in keys
                   if self.value(key) and dao.shm_info(self.value(key)) is None]
        if missing:
            QMessageBox.warning(self, 'F&F', 'SHM not found (set it in the SHMs box):\n'
                                + '\n'.join(missing))
        return bool(missing)

    def launch(self, kind, args):
        if self.proc is not None:
            return
        if self.app is None or not os.path.exists(self.app):
            QMessageBox.warning(self, 'F&F', 'daoFastAndFurious.py not found (PATH, $DAOROOT/bin)')
            return
        self.saveSettings()
        os.makedirs(self.value('workDir'), exist_ok=True)
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.setWorkingDirectory(self.value('workDir'))
        self.proc.readyReadStandardOutput.connect(self.readOutput)
        self.proc.finished.connect(self.finished)
        self.procKind = kind
        self.outBuf = ''
        cmd = [sys.executable, '-u', self.app] + args
        self.append('$ ' + ' '.join(cmd[2:]))
        self.proc.start(cmd[0], cmd[1:])
        self.setBusy(kind)

    def readOutput(self):
        self.outBuf += bytes(self.proc.readAllStandardOutput()).decode(errors='replace')
        parts = re.split(r'[\r\n]', self.outBuf)
        self.outBuf = parts.pop()
        for line in parts:
            self.handleLine(line)

    def handleLine(self, line):
        if not line.strip() or '[INFO]' in line:
            return
        m = ITERATION.search(line)
        if m:
            self.strehl.append(float(m.group(2)))
            self.strehlCurve.setData(np.arange(1, len(self.strehl) + 1), self.strehl)
            self.lblStatus.setText(f'running: {line.strip()}')
            return
        m = CALIB_RESULT.search(line)
        if m:
            corr, strehl = float(m.group(3)), float(m.group(4))
            if corr < 0.3:
                self.warning = (f'Calibration correlation {corr:.3f} (good: > 0.5). Check the '
                                f'pixels per lambda/D, the crop and the poke amplitude.')
            elif strehl < 0.5:
                self.warning = (f'Calibrated on an aberrated PSF (Strehl ~ {strehl:.2f}): '
                                f'calibrate with the DM flat, the test aberration cleared.')
        self.append(line)

    def finished(self, code, _status):
        if self.outBuf:
            self.handleLine(self.outBuf)
        self.append(f'[{self.procKind} finished, exit code {code}]')
        self.proc = None
        self.procKind = None
        self.setBusy(None)
        self.refreshFiles()
        if self.warning:
            QMessageBox.warning(self, 'F&F', self.warning)
            self.warning = None

    def stopProcess(self):
        if self.proc is not None:
            # SIGINT: the loop stops cleanly, a calibration restores its output
            os.kill(int(self.proc.processId()), signal.SIGINT)

    def setBusy(self, kind):
        idle = kind is None
        # the loop and a calibration write the output: no load meanwhile
        self.btnLoadCmd.setEnabled(idle)
        for b in (self.btnBasis, self.btnCalib, self.btnStart, self.btnZero):
            b.setEnabled(idle)
        self.btnStop.setEnabled(not idle)
        self.btnHold.setEnabled(kind == 'run')
        if idle:
            self.btnHold.setChecked(False)
        self.lblStatus.setText('idle' if idle else f'{kind}...')

    # --------------------------------------------------------------- steps
    def buildBasis(self):
        if self.missingShms(('map', 'm2a')):
            return
        args =['basis', self.path('ffBasis.npz'), '-m', self.value('map'), '-z', self.value('m2a'),
                '-M', str(self.value('modes')), '-r', str(self.value('res')),
                '-c', str(self.value('coupling'))]
        if self.value('diameter') > 0:
            args += ['-D', str(self.value('diameter'))]
        self.launch('basis', args)

    def calibrate(self):
        if not os.path.exists(self.path('ffBasis.npz')):
            QMessageBox.warning(self, 'F&F', 'Build the basis first')
            return
        if self.missingShms(('camera', 'background', 'output', 'm2a', 'im')):
            return
        args = ['calibrate', self.path('ffCalib.npz')] + self.common() + [
            '-a', str(self.value('amp')), '-k', str(self.value('calModes'))]
        if self.value('fitSamp'):
            args.append('-f')
        self.launch('calibrate', args)

    def startLoop(self):
        for name, what in (('ffBasis.npz', 'Build the basis'), ('ffCalib.npz', 'Calibrate')):
            if not os.path.exists(self.path(name)):
                QMessageBox.warning(self, 'F&F', f'{what} first')
                return
        if self.missingShms(('camera', 'background', 'output', 'm2a', 'im')):
            return
        self.refreshFiles()
        c = self.calib
        if int(c['size']) != self.value('size'):
            QMessageBox.warning(self, 'F&F', f'The calibration was done with a crop of '
                                f'{int(c["size"])} px: calibrate again, or set it back')
            return
        if not self.value('fitSamp') and abs(c['samp'] - self.value('samp')) > 1e-3 * c['samp']:
            QMessageBox.warning(self, 'F&F', f'The calibration was done with {c["samp"]:.4g} px '
                                f'per lambda/D, the field says {self.value("samp"):.4g}: the loop '
                                f'uses the calibration\'s. Calibrate again, or set it back')
            return
        shape = self.cameraShape()
        if 'frame' in c and shape is not None and tuple(int(n) for n in c['frame']) != shape:
            QMessageBox.warning(self, 'F&F', f'The camera frame is {shape[0]} x {shape[1]}, the '
                                f'calibration was done on {int(c["frame"][0])} x '
                                f'{int(c["frame"][1])} (ROI changed?): calibrate again')
            return
        if c['correlation'] < 0.3 and QMessageBox.question(
                self, 'F&F', f'The calibration\'s correlation is {c["correlation"]:.3f} (good: '
                f'> 0.5): the sampling, the crop or the pokes are likely wrong, the loop will '
                f'not converge. Start anyway?') != QMessageBox.Yes:
            return
        self.createControlShms()
        phaseName = f'{self.value("ctrlPrefix")}Phase.im.shm'
        thetaName = f'{self.value("ctrlPrefix")}Theta.im.shm'
        args = ['run'] + self.common() + [
            '-C', self.path('ffCalib.npz'), '-g', str(self.value('gain')),
            '-l', str(self.value('leak')), '-k', str(self.value('iterations')),
            '-G', self.ctrl['gain'][0], '-K', self.ctrl['leak'][0], '-e', self.ctrl['enable'][0],
            '-p', phaseName, '-t', thetaName, '-s', self.path('ffTheta.npy')]
        if self.value('restore'):
            args.append('-R')
        self.strehl = []
        self.strehlCurve.setData([], [])
        self.modesBars.setOpts(x=[], height=[])
        self.phaseShm = None
        self.phaseName = phaseName
        self.phaseCnt = None
        self.thetaShm = None
        self.thetaName = thetaName
        self.thetaCnt = None
        self.launch('run', args)

    def zeroOutput(self):
        name = self.value('output')
        if QMessageBox.question(self, 'F&F', f'Write zeros to {name}?\n(not for a WFS reference)') \
                != QMessageBox.Yes:
            return
        self.writeZeros(name)

    def writeZeros(self, name):
        try:
            shm = dao.shm(name)
            d = np.asarray(shm.get_data())
            shm.set_data(np.zeros(d.shape, dtype=d.dtype))
            self.append(f'{name} zeroed')
        except Exception as e:
            self.append(f'{name}: {e}')

    def saveSession(self):
        '''An npz with all a restart needs: the output SHM's content (out0 + T theta: the
        correction applied), the settings (JSON) and the basis and calibration files (bytes).'''
        name = self.value('output')
        if self.missingShms(('output',)):
            return
        os.makedirs(self.value('workDir'), exist_ok=True)
        default = self.path(time.strftime('ffSession_%Y%m%d_%H%M%S.npz'))
        path, _ = QFileDialog.getSaveFileName(self, 'Save the session', default, 'npz (*.npz)')
        if not path:
            return
        try:
            d = np.asarray(dao.shm(name).get_data())
            data = dict(command=d, settings=json.dumps({k: self.value(k) for k in FIELDS}),
                        time=time.strftime('%Y-%m-%dT%H:%M:%S'))
            for key, file in SESSION_FILES.items():
                if os.path.exists(self.path(file)):
                    with open(self.path(file), 'rb') as fd:
                        data[key] = np.frombuffer(fd.read(), dtype=np.uint8)
            np.savez(path, **data)
            self.saveSettings()
            kept = ', '.join(SESSION_FILES[k] for k in SESSION_FILES if k in data) or 'no basis/calibration'
            self.append(f'session saved to {path}: {name} (rms {np.std(d):.4g}, max |.| '
                        f'{np.abs(d).max():.4g}), the settings, {kept}')
        except Exception as e:
            self.append(f'save session: {e}')

    def loadSession(self):
        '''A saved session: the settings, the basis and calibration files (in the session's
        work directory) and the command written to its output SHM; the loop, started next,
        starts from that command.'''
        path, _ = QFileDialog.getOpenFileName(self, 'Load a session', self.value('workDir'),
                                              'npz (*.npz)')
        if not path:
            return
        try:
            with np.load(path) as f:
                cmd = f['command']
                settings = json.loads(str(f['settings']))
                files = {SESSION_FILES[k]: f[k].tobytes() for k in SESSION_FILES if k in f}
                saved = str(f['time']) if 'time' in f else '?'
            name = settings.get('output', self.value('output'))
            workDir = settings.get('workDir', self.value('workDir'))
            if not os.path.exists(name):
                QMessageBox.warning(self, 'F&F', f'{path}: the output SHM {name} does not exist')
                return
            shm = dao.shm(name)
            d = np.asarray(shm.get_data())
            if cmd.size != d.size:
                QMessageBox.warning(self, 'F&F', f'{path}: {cmd.size} values, {name} has {d.size}')
                return
            overwritten = [n for n in files if os.path.exists(os.path.join(workDir, n))]
            if QMessageBox.question(
                    self, 'F&F', f'Load the session saved {saved}?\n\n'
                    f'- the settings restored (output {name})\n'
                    f'- {", ".join(files) or "no files"} written to {workDir}'
                    + (f' (replacing {", ".join(overwritten)})' if overwritten else '') + '\n'
                    f'- the command written to {name}: rms {np.std(cmd):.4g}, '
                    f'max |.| {np.abs(cmd).max():.4g}') != QMessageBox.Yes:
                return
            for key, v in settings.items():
                if key in FIELDS:
                    self.setValue(key, v)
            os.makedirs(workDir, exist_ok=True)
            for n, b in files.items():
                with open(os.path.join(workDir, n), 'wb') as fd:
                    fd.write(b)
            shm.set_data(cmd.reshape(d.shape).astype(d.dtype))
            self.saveSettings()
            self.createControlShms()
            self.refreshFiles()
            self.append(f'session {path} loaded: settings, {", ".join(files) or "no files"}, '
                        f'command written to {name}')
        except Exception as e:
            self.append(f'load session: {e}')

    def applyAberration(self):
        if self.missingShms(('m2a', 'abChannel')):
            return
        try:
            m2a = np.asarray(dao.shm(self.value('m2a')).get_data(), dtype=np.float64)
            n = min(self.value('modes'), m2a.shape[1])
            c = np.random.default_rng(self.value('abSeed')).normal(size=n) * self.value('abAmp')
            shm = dao.shm(self.value('abChannel'))
            d = np.asarray(shm.get_data())
            shm.set_data((m2a[:, :n] @ c).reshape(d.shape).astype(d.dtype))
            self.append(f'test aberration on {self.value("abChannel")}: {n} modes x '
                        f'{self.value("abAmp")}, seed {self.value("abSeed")}')
        except Exception as e:
            self.append(f'test aberration: {e}')

    def clearAberration(self):
        self.writeZeros(self.value('abChannel'))

    # ------------------------------------------------------------ displays
    def cameraHandle(self):
        '''The camera SHM; reopened when it is another file (a new ROI re-creates it). Raises
        when it is missing or not ready (header check: nothing is opened then).'''
        name = self.value('camera')
        ino = os.stat(name).st_ino
        if self.camShm is None or self.camName != name or self.camIno != ino:
            self.camShm = None
            if dao.shm_info(name) is None:
                raise FileNotFoundError(name)
            self.camShm = dao.shm(name)
            self.camName, self.camIno = name, ino
            self.camCnt = None
        return self.camShm

    def cameraShape(self):
        '''The camera frame's shape, from its header (nothing opened), None if missing.'''
        info = dao.shm_info(self.value('camera'))
        return info['shape'] if info is not None else None

    def psfCenter(self, frame):
        '''findCenter of the frame, cached until the ROI (camera file or shape) changes;
        refreshed every 5 s meanwhile in case the PSF was not there yet.'''
        key = (self.camName, self.camIno, frame.shape)
        now = time.time()
        if self.foundCenter is None or self.foundCenter[0] != key or now - self.foundCenter[1] > 5:
            self.foundCenter = (key, now, ff.findCenter(frame))
        return self.foundCenter[2]

    def updatePsf(self):
        '''The PSF display, redrawn only when the camera counter (or what the crop depends
        on) changed.'''
        try:
            shm = self.cameraHandle()
            cnt = shm.get_counter()
            key = (self.center, None if self.calib is None else self.calib.get('frame'),
                   self.value('size'))
            if cnt == self.camCnt and key == self.psfKey:
                return
            frame = np.asarray(shm.get_data(), dtype=np.float64)
            self.camCnt, self.psfKey = cnt, key
            # the calibrated centre is in the calibration's frame: another ROI, the PSF found
            calFrame = tuple(int(n) for n in self.calib['frame']) \
                if self.calib and 'frame' in self.calib else None
            outside = self.center is not None and not (0 <= self.center[0] < frame.shape[0]
                                                       and 0 <= self.center[1] < frame.shape[1])
            if self.center is None or outside or (calFrame and calFrame != frame.shape):
                center = self.psfCenter(frame)
                title = 'PSF (log)' if self.center is None else \
                    'PSF (log): ROI changed since the calibration, calibrate again'
            else:
                center, title = self.center, 'PSF (log)'
            self.psfPlot.setTitle(title)
            img = ff.crop(frame, center, self.value('size'))
            self.psfImg.setImage(np.log10(np.clip(img, 0, None) + 1).T, autoLevels=True)
        except Exception:
            self.camShm = None

    @staticmethod
    def openReady(shm, name):
        '''shm, or name opened once it is a ready dao SHM (header check, else None).'''
        if shm is None and name and dao.shm_info(name) is not None:
            shm = dao.shm(name)
        return shm

    def updateDisplays(self):
        self.updatePsf()
        if self.procKind == 'run':
            try:
                self.phaseShm = self.openReady(self.phaseShm, self.phaseName)
                if self.phaseShm is not None:
                    cnt = self.phaseShm.get_counter()
                    if cnt != self.phaseCnt:
                        self.phaseCnt = cnt
                        self.phaseImg.setImage(np.asarray(self.phaseShm.get_data()).T, autoLevels=True)
            except Exception:
                self.phaseShm = self.phaseCnt = None
            try:
                self.thetaShm = self.openReady(self.thetaShm, self.thetaName)
                if self.thetaShm is not None:
                    cnt = self.thetaShm.get_counter()
                    if cnt != self.thetaCnt:
                        self.thetaCnt = cnt
                        theta = np.asarray(self.thetaShm.get_data(), dtype=np.float64).ravel()
                        self.modesBars.setOpts(x=np.arange(theta.size), height=theta)
                        self.theta = theta
                        self.scaleModes()
            except Exception:
                self.thetaShm = self.thetaCnt = None

    def scaleModes(self):
        '''The modes' vertical scale, symmetric about 0.'''
        if self.value('modesAuto'):
            r = 1.1 * np.abs(self.theta).max() if self.theta.size else 0.0
            r = r if r > 0 else 1e-3
        else:
            r = self.value('modesRange')
        self.modesPlot.setYRange(-r, r, padding=0)
        self.modesPlot.setXRange(-0.5, max(self.theta.size, 1) - 0.5, padding=0)

    def append(self, text):
        self.log.appendPlainText(text)

    def closeEvent(self, event):
        self.saveSettings()
        if self.proc is not None:
            self.stopProcess()
            self.proc.waitForFinished(5000)
        event.accept()


def main():
    try:
        opts, _ = getopt.getopt(sys.argv[1:], 'hi:o:z:m:w:', ['light', 'help'])
    except getopt.GetoptError as e:
        print(e)
        print(__doc__)
        sys.exit(2)
    keys = {'-i': 'camera', '-o': 'output', '-z': 'm2a', '-m': 'map', '-w': 'workDir'}
    overrides, light = {}, False
    for opt, arg in opts:
        if opt in ('-h', '--help'):
            print(__doc__)
            sys.exit(0)
        elif opt == '--light':
            light = True
        else:
            overrides[keys[opt]] = arg
    app = QApplication(sys.argv)
    # dao logo in the window's title bar
    logo = os.path.join(os.getenv('DAOROOT', ''), 'data', 'daoLogo.png')
    if os.path.exists(logo):
        app.setWindowIcon(QIcon(logo))
    app.setStyleSheet(make_stylesheet(light))
    pg.setConfigOption('background', '#f0f0f0' if light else '#1e1e1e')
    pg.setConfigOption('foreground', '#000000' if light else '#cccccc')
    win = Main(overrides, light)
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
