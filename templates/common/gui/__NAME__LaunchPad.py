#!/usr/bin/env python3
"""
__NAME__LaunchPad.py -- the __NAME__ launchpad: start and stop the pipeline and the twin,
open and close the GUIs, the daoTools tools wired to the __NAME__ shared memories.

    __NAME__LaunchPad.py

Pipeline: its source (the twin, random frames, none) and processing (one CPU pipeline
process, one process per stage, the GPU pipeline), Start (__NAME__Start) and Stop
(__NAME__Stop), close and open the loop. Twin: start, stop, turbulence on and off.
GUIs: each button starts its GUI, detached, and stops it when clicked again (green while
it runs). A tool not on the PATH is greyed out; each button's tooltip is its command.
The commands' output goes to the log at the bottom.

The launchpad runs on the CPUs the real-time processes do not use (daoTools' daoRtPin),
so the GUIs it starts inherit them; the pipeline and the twin are started with every
CPU, their scripts pin them. GUIs get DAO_SHM_AUTO_REATTACH=1: their SHMs follow a
restart of the pipeline (daoBase).
"""
import argparse
import os
import shlex
import shutil
import signal
import subprocess
import sys

from PyQt5.QtCore import QProcess, QTimer
from PyQt5.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QMainWindow,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

try:
    from daoAoWidgets import dao_logo, set_dao_icon
except ImportError:                                   # daoTools' Python library missing
    dao_logo = set_dao_icon = None

NAME = '__NAME__'
NB_RT_ROLES = 7                   # the real-time roles __NAME__Start pins (its ROLES)
DM_CHANNELS = 'loop,pokes,flat,disturbance'


def shm(name):
    return f'/tmp/{NAME}{name}.im.shm'


# --- the buttons: (label, command); the first word must be on the PATH -------------------
GUIS = [
    ('Main control', [f'{NAME}Ctrl.py']),
    ('Calibration', [f'{NAME}CalibrateCtrl.py']),
    ('DM modes', [f'{NAME}DmCtrl.py']),
]

TOOLS = [
    ('SHM viewer', ['daoShmViewer.py']),
    ('Telemetry (DAQ)', ['daoDAQCtrl.py']),
    ('WFS image', ['daoImgDisp.py', shm('WfsRaw')]),
    ('Science image', ['daoImgDisp.py', shm('SciImg'), '--cmap', 'hot']),
    ('DM display', ['daoDmDisp.py', '-s', f'{NAME}DmCmd', '-m', f'{NAME}DmMap', '-n', '4', '-l', DM_CHANNELS]),
    ('DM channels', ['daoDmChannelsCtrl.py', '-s', f'{NAME}DmCmd', '-m', f'{NAME}DmMap', '-z', f'{NAME}M2A',
                     '-l', DM_CHANNELS]),
    ('Latency (WFS -> DM)', ['daoTimeDiffDisp.py', shm('WfsRaw'), shm('DmCmd')]),
    ('Fast && Furious', ['daoFastAndFuriousCtrl.py', '-i', shm('SciImg'), '-o', shm('DmCmd02'),
                        '-z', shm('M2A'), '-m', shm('DmMap')]),
    ('Error transfer function', ['daoEtfDisp.py', '--loop', shm('LoopEnable'), '--gain', shm('LoopGain'),
                                 '--modes', shm('Modes'), '--dist', shm('DmCmd03'), '--m2a', shm('M2A'),
                                 '--fps', shm('WfsCamFps')]),
]

SOURCES = [('twin', []), ('random frames', ['--random']), ('none (camera, external twin)', ['--sim'])]
MODES = [('CPU pipeline', ['--cpu-pipeline']), ('one process per stage', ['--separate']),
         ('GPU pipeline (GPU 0)', ['--gpu-pipeline', '0'])]

GO = ('QPushButton { background-color:#1f5130; border:1px solid #3fae63; color:#ffffff; font-weight:bold; }'
      'QPushButton:hover { background-color:#276b3d; }')
HALT = ('QPushButton { background-color:#5a1f1f; border:1px solid #c0504d; color:#ffffff; font-weight:bold; }'
        'QPushButton:hover { background-color:#753030; }')

STYLE = """
    QMainWindow, QWidget { background-color: #1e1e1e; color: #cccccc; }
    QPushButton { background-color: #3a3a3a; color: #cccccc; border: 1px solid #555555;
                  padding: 6px 8px; border-radius: 3px; text-align: left; }
    QPushButton:hover    { background-color: #4a4a4a; }
    QPushButton:pressed  { background-color: #555555; }
    QPushButton:disabled { color: #777777; border-color: #444444; }
    QPushButton[running="true"] { background-color: #1f5130; border-color: #3fae63; color: #ffffff; }
    QComboBox, QPlainTextEdit { background-color: #2a2a2a; color: #cccccc; border: 1px solid #555555; }
    QLabel[section="true"] { color: #7fb2ff; font-weight: bold; padding-top: 6px; }
    QCheckBox::indicator { width: 13px; height: 13px; border: 1px solid #888888; background: #2a2a2a; }
    QCheckBox::indicator:checked { background: #3fae63; border-color: #3fae63; }
"""


def other_cpus():
    """The CPUs the real-time processes do not use (daoRtPin), as a set; None if unknown."""
    if not shutil.which('daoRtPin') or not hasattr(os, 'sched_setaffinity'):
        return None
    try:
        out = subprocess.run(['bash', '-c', f'source "$(command -v daoRtPin)" && dao_other_cpus {NB_RT_ROLES}'],
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:                                 # noqa: BLE001
        return None
    cpus = set()
    for part in filter(None, out.split(',')):
        lo, _, hi = part.partition('-')
        cpus.update(range(int(lo), int(hi or lo) + 1))
    return cpus or None


def tmux_sessions():
    r = subprocess.run(['tmux', 'ls', '-F', '#{session_name}'], capture_output=True, text=True)
    return r.stdout.split() if r.returncode == 0 else []


class LaunchPad(QMainWindow):
    def __init__(self, all_cpus, pinned):
        super().__init__()
        self.all_cpus = all_cpus                      # for the pipeline and the twin
        self.procs = {}                               # GUI label -> Popen
        self.buttons = {}                             # GUI label -> button
        self.runner = None                            # the pipeline / twin command running
        self.runner_cmd = ''
        self.setWindowTitle(f'{NAME} launchpad')
        self.setStyleSheet(STYLE)
        root = QWidget()
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)

        # header: the logo, the name, the states
        head = QHBoxLayout()
        logo = dao_logo(48) if dao_logo else None
        if logo is not None:
            img = QLabel()
            img.setPixmap(logo)
            head.addWidget(img)
        title = QLabel(f'{NAME}')
        title.setStyleSheet('font-size: 16px; font-weight: bold;')
        head.addWidget(title)
        head.addStretch()
        self.state = QLabel()
        head.addWidget(self.state)
        lay.addLayout(head)

        # pipeline
        lay.addWidget(self.section('Pipeline'))
        row = QHBoxLayout()
        self.source = QComboBox()
        self.source.addItems([s for s, _ in SOURCES])
        self.mode = QComboBox()
        self.mode.addItems([m for m, _ in MODES])
        self.atm = QCheckBox('turbulence')
        row.addWidget(self.source)
        row.addWidget(self.mode)
        row.addWidget(self.atm)
        lay.addLayout(row)
        grid = QGridLayout()
        start = self.cmd_button(grid, 0, 0, 'Start the pipeline', lambda: [f'{NAME}Start'] + self.start_options())
        stop = self.cmd_button(grid, 0, 1, 'Stop the pipeline', lambda: [f'{NAME}Stop'])
        start.setStyleSheet(GO)
        stop.setStyleSheet(HALT)
        self.cmd_button(grid, 1, 0, 'Close the loop', lambda: [f'{NAME}CloseLoop.py'])
        self.cmd_button(grid, 1, 1, 'Open the loop', lambda: [f'{NAME}OpenLoop.py'])
        lay.addLayout(grid)

        # twin
        # GUIs, then the daoTools tools
        lay.addWidget(self.section(f'{NAME} GUIs'))
        for label, cmd in GUIS:
            lay.addWidget(self.gui_button(label, cmd))
        lay.addWidget(self.section('daoTools'))
        grid = QGridLayout()
        for i, (label, cmd) in enumerate(TOOLS):
            grid.addWidget(self.gui_button(label, cmd), i // 2, i % 2)
        lay.addLayout(grid)

        # the twin, last: Start above (source: twin) already starts it
        lay.addWidget(self.section('Twin'))
        hint = QLabel('Not needed after the pipeline\'s Start: with the source "twin", Start\n'
                      'starts the twin too. By hand: with the source "none", or to restart it.')
        hint.setStyleSheet('color:#888888; font-size:11px;')
        lay.addWidget(hint)
        grid = QGridLayout()
        self.twinStart = self.cmd_button(grid, 0, 0, 'Start the twin', lambda: [f'{NAME}TwinStart'] + (['--atm'] if self.atm.isChecked() else []))
        self.cmd_button(grid, 0, 1, 'Stop the twin', lambda: [f'{NAME}TwinStop'])
        self.cmd_button(grid, 1, 0, 'Turbulence on', lambda: [f'{NAME}TwinSetAtm.py', 'on'])
        self.cmd_button(grid, 1, 1, 'Turbulence off', lambda: [f'{NAME}TwinSetAtm.py', 'off'])
        grid.addWidget(self.gui_button('Twin control', [f'{NAME}TwinCtrl.py']), 2, 0, 1, 2)
        lay.addLayout(grid)

        # the log
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.log.setFixedHeight(130)
        lay.addWidget(self.log)
        self.say(pinned)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

    # --- building blocks --------------------------------------------------------------
    @staticmethod
    def section(text):
        lab = QLabel(text)
        lab.setProperty('section', True)
        return lab

    def start_options(self):
        opts = SOURCES[self.source.currentIndex()][1] + MODES[self.mode.currentIndex()][1]
        return opts + (['--atm'] if self.atm.isChecked() and self.source.currentIndex() == 0 else [])

    def cmd_button(self, grid, r, c, label, make_cmd):
        """A command run to its end (start / stop scripts), its output in the log."""
        b = QPushButton(label)
        prog = make_cmd()[0]
        if shutil.which(prog) is None:
            b.setEnabled(False)
            b.setToolTip(f'not on the PATH: {prog}')
        else:
            b.setToolTip(shlex.join(make_cmd()))
        b.clicked.connect(lambda: self.run(make_cmd()))
        grid.addWidget(b, r, c)
        return b

    def gui_button(self, label, cmd):
        """A GUI: started detached, stopped when clicked again (green while it runs)."""
        b = QPushButton(label)
        if shutil.which(cmd[0]) is None:
            b.setEnabled(False)
            b.setToolTip(f'not on the PATH: {cmd[0]}')
        else:
            b.setToolTip(shlex.join(cmd))
        b.clicked.connect(lambda: self.toggle(label, cmd))
        self.buttons[label] = b
        return b

    def say(self, text):
        self.log.appendPlainText(text.rstrip())

    # --- actions ----------------------------------------------------------------------
    def run(self, cmd):
        """Start / stop scripts: one at a time, with every CPU (their scripts pin)."""
        if self.runner is not None and self.runner.state() != QProcess.NotRunning:
            self.say(f'busy: {self.runner_cmd} is still running')
            return
        self.say('$ ' + shlex.join(cmd))
        p = QProcess(self)
        p.setProcessChannelMode(QProcess.MergedChannels)
        p.readyReadStandardOutput.connect(lambda: self.say(bytes(p.readAllStandardOutput()).decode(errors='replace')))
        p.finished.connect(lambda code, _status: (self.say(f'[exit {code}]'), self.refresh()))
        # taskset: the launchpad's own CPUs are the non-real-time ones only
        cpus = ','.join(map(str, sorted(self.all_cpus))) if self.all_cpus else None
        if cpus and shutil.which('taskset'):
            p.start('taskset', ['-c', cpus] + cmd)
        else:
            p.start(cmd[0], cmd[1:])
        self.runner, self.runner_cmd = p, shlex.join(cmd)

    def toggle(self, label, cmd):
        p = self.procs.get(label)
        if p is not None and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)      # its own session: the GUI and its children
            except ProcessLookupError:
                pass
            self.say(f'stopped {label}')
        else:
            env = dict(os.environ, DAO_SHM_AUTO_REATTACH='1')
            try:
                self.procs[label] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                     stderr=subprocess.DEVNULL, start_new_session=True, env=env)
                self.say(f'started {label}: {shlex.join(cmd)}')
            except OSError as e:
                self.say(f'{label}: {e}')
        QTimer.singleShot(300, self.refresh)

    def refresh(self):
        """GUI buttons green while their GUI runs; the pipeline's and twin's states."""
        for label, b in self.buttons.items():
            p = self.procs.get(label)
            running = p is not None and p.poll() is None
            if b.property('running') != running:
                b.setProperty('running', running)
                b.style().unpolish(b)
                b.style().polish(b)
        sessions = tmux_sessions()
        stages = [s for s in sessions if s.startswith(f'{NAME}_')]
        twin = f'{NAME}Twin' in sessions
        # the twin runs (the pipeline's Start with the source twin starts it): no second start
        if shutil.which(f'{NAME}TwinStart'):
            self.twinStart.setEnabled(not twin)
            self.twinStart.setText('Twin running (started with the pipeline)' if twin and stages
                                   else 'Twin running' if twin else 'Start the twin')
        dot = lambda on: '<span style="color:#3fae63">●</span>' if on else '<span style="color:#777">●</span>'
        self.state.setText(f'{dot(bool(stages))} pipeline ({len(stages)} sessions) &nbsp; {dot(twin)} twin')

    def closeEvent(self, e):
        """The GUIs started here keep running (they are detached), as the pipeline."""
        super().closeEvent(e)


EXAMPLES = """examples:
  __NAME__LaunchPad.py            the launchpad, its messages in this terminal
  __NAME__                        the same, detached from the terminal
"""


def main():
    argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    all_cpus = os.sched_getaffinity(0) if hasattr(os, 'sched_getaffinity') else None
    cpus = other_cpus()
    if cpus:
        try:
            os.sched_setaffinity(0, cpus)             # before Qt starts its threads
            pinned = f'CPUs: {len(cpus)} non-real-time CPUs (daoRtPin), the GUIs inherit them'
        except OSError as e:
            pinned = f'CPUs: not pinned ({e})'
    else:
        pinned = 'CPUs: not pinned (no daoRtPin or no real-time CPUs)'
    app = QApplication(sys.argv[:1])
    if set_dao_icon:
        set_dao_icon(app)
    win = LaunchPad(all_cpus, pinned)
    win.resize(440, 880)
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
