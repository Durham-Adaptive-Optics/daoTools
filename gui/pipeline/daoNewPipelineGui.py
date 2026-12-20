#!/usr/bin/env python3
"""
daoNewPipelineGui.py -- daoNewPipeline.py's quick start in a window.

    daoNewPipelineGui.py [-o FOLDER] [--name NAME]      (default ~/dev, myAos)

Choose the WFS type, name the project, fill in its dimensions: the YAML configuration
is shown as it will be written (the example's, with its comments; it can be edited
there too). Then, in order:

    1. Create the project     daoNewPipeline.py <config> -o <folder>/<name> [--no-twin]
    2. Build and install      waf configure --prefix=$DAOROOT && waf install, in the project
    3. Open the launchpad     <name>: start the pipeline, the GUIs, the tools

Each step's output goes to the log below; a step is enabled once the one before it
succeeded. The twin needs OOPAO: its state is shown, and "Install OOPAO" runs
python3 -m pip install oopao when it is missing (only when clicked).
"""
import os
import re
import shutil
import subprocess
import sys

from PyQt5.QtCore import QProcess, Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QPlainTextEdit, QPushButton, QSpinBox,
    QSplitter, QVBoxLayout, QWidget,
)

try:
    from daoAoWidgets import dao_logo, set_dao_icon
except ImportError:
    dao_logo = set_dao_icon = None

TYPES = [('Shack-Hartmann', 'shack_hartmann'), ('Pyramid', 'pyramid')]

# the fields of the form: (section, key, label, kind, range or None, tooltip); kind: int, float, str
FIELDS = {
    'shack_hartmann': [
        ('wfs', 'nbSuba', 'sub-apertures across', 'int', (2, 200), 'the frame is nbSuba x subaSize pixels square'),
        ('wfs', 'subaSize', 'pixels per sub-aperture', 'int', (3, 64), ''),
        ('wfs', 'nModes', 'modes reconstructed', 'int', (1, 10000), 'columns of M2A, fewer than the actuators'),
        ('wfs', 'obstruction', 'central obstruction', 'float', (0.0, 0.9), 'fraction of the diameter'),
        ('wfs', 'lightRatio', 'valid sub-aperture light', 'float', (0.0, 1.0),
         'a sub-aperture is valid with this fraction of it inside the pupil'),
        ('wfs', 'threshold', 'centroider threshold', 'float', (0.0, 1.0), "fraction of each spot's maximum"),
        ('wfs', 'minFlux', 'minimum flux', 'float', (0.0, 1e9), 'sub-apertures with less flux give slopes (0, 0)'),
    ],
    'pyramid': [
        ('wfs', 'sizeX', 'frame width [pixels]', 'int', (8, 4096), ''),
        ('wfs', 'sizeY', 'frame height [pixels]', 'int', (8, 4096), ''),
        ('wfs', 'pupilDiameter', 'pupil diameter [pixels]', 'int', (2, 4096), 'the 4 pupil images'),
        ('wfs', 'pupilSeparation', 'pupil separation [pixels]', 'int', (2, 4096),
         'distance between the pupil centres, around the frame centre'),
        ('wfs', 'pupilMargin', 'Pup margin [pixels]', 'float', (0.0, 100.0),
         'Pup (the signal pixels): the pupil discs widened by this'),
        ('wfs', 'nModes', 'modes reconstructed', 'int', (1, 10000), 'columns of M2A, fewer than the actuators'),
    ],
}
COMMON = [
    ('dm', 'nActuators', 'DM actuators', 'int', (1, 100000), 'dm.map gives their layout (default: ALPAO DM97-15)'),
    ('loop', 'rateHz', 'random-source rate [Hz]', 'float', (1.0, 100000.0), 'frame rate of Start --random'),
    ('loop', 'gain', 'loop gain', 'float', (0.0, 2.0), ''),
    ('loop', 'leak', 'loop leak', 'float', (0.0, 1.0), ''),
    ('cameras.wfs', 'ctrl', 'WFS camera GUI', 'str', None, "the command of the WFS camera's control GUI (empty: none)"),
    ('cameras.sci', 'ctrl', 'science camera GUI', 'str', None, "the same for the science camera"),
]

STYLE = """
    QMainWindow, QWidget { background-color:#1e1e1e; color:#cccccc; }
    QGroupBox { border:1px solid #2dd4bf; border-radius:6px; margin-top:12px; padding-top:6px; }
    QGroupBox::title { subcontrol-origin: margin; left: 8px; color:#2dd4bf; font-weight:bold; }
    QPushButton { background-color:#3a3a3a; color:#cccccc; border:1px solid #555; padding:6px 10px;
                  border-radius:3px; }
    QPushButton:hover { background-color:#4a4a4a; }
    QPushButton:disabled { color:#666666; border-color:#444444; background-color:#2a2a2a; }
    QPushButton[step="true"] { background-color:#1f5130; border-color:#3fae63; color:#ffffff; font-weight:bold; }
    QPushButton[step="true"]:disabled { background-color:#2a2a2a; border-color:#444444; color:#666666; }
    QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {
        background-color:#2a2a2a; color:#cccccc; border:1px solid #555; }
    QCheckBox::indicator { width:13px; height:13px; border:1px solid #888; background:#2a2a2a; border-radius:2px; }
    QCheckBox::indicator:checked { background:#3fae63; border-color:#3fae63; }
"""


def generator():
    """daoNewPipeline.py: the one of this source tree when run from it, else the one on the PATH."""
    here = os.path.dirname(os.path.realpath(__file__))
    src = os.path.realpath(os.path.join(here, '..', '..', 'apps', 'pipeline', 'daoNewPipeline.py'))
    if os.path.isfile(src):
        return [sys.executable, src]
    return [shutil.which('daoNewPipeline.py') or 'daoNewPipeline.py']


def example(wfs_type):
    return subprocess.run(generator() + ['--example', wfs_type], capture_output=True, text=True).stdout


def oopao_found():
    probe = "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('OOPAO') else 1)"
    return subprocess.run(['python3', '-c', probe], capture_output=True).returncode == 0


def render(text, values):
    """The example's YAML with the values of the form, its comments and layout kept.
    values: {'section.key' or 'section.sub.key': value}."""
    out, path = [], []
    for line in text.splitlines():
        m = re.match(r'^(\s*)([A-Za-z_]\w*):(\s*)([^#\n]*?)(\s*)(#.*)?$', line)
        if not m:
            out.append(line)
            continue
        indent, key, sp, val, sp2, comment = m.groups()
        level = len(indent) // 2
        path = path[:level] + [key]
        full = '.'.join(path)
        if full in values and val != '':
            v = values[full]
            if isinstance(v, str):
                new = v if re.match(r'^[A-Za-z0-9_./-]+$', v) else '"' + v.replace('"', '\\"') + '"'
            elif isinstance(v, float):
                new = f'{v:.1f}' if v == int(v) else f'{v:g}'
            else:
                new = str(v)
            # keep the comment's column when the value fits
            width = len(val) + len(sp2)
            pad = sp2 if len(new) == len(val) else ' ' * max(1, width - len(new))
            line = f'{indent}{key}:{sp}{new}' + (pad + comment if comment else '')
        out.append(line)
    return '\n'.join(out) + '\n'


class NewPipelineGui(QMainWindow):
    def __init__(self, folder='~/dev', name='myAos'):
        super().__init__()
        self.setWindowTitle('New AO pipeline')
        self.setStyleSheet(STYLE)
        self.proc = None
        self.widgets = {}
        self._updating = False
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)

        head = QHBoxLayout()
        logo = dao_logo(40) if dao_logo else None
        if logo is not None:
            img = QLabel()
            img.setPixmap(logo)
            head.addWidget(img)
        title = QLabel('New AO pipeline: daoNewPipeline.py, step by step')
        title.setStyleSheet('font-size:15px; font-weight:bold;')
        head.addWidget(title)
        head.addStretch()
        outer.addLayout(head)

        split = QSplitter(Qt.Horizontal)
        outer.addWidget(split, 1)

        # left: the project and its configuration
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        proj = QGroupBox('Project')
        pf = QFormLayout(proj)
        self.type = QComboBox()
        self.type.addItems([t for t, _ in TYPES])
        self.type.currentIndexChanged.connect(self.type_changed)
        pf.addRow('WFS type', self.type)
        self.name = QLineEdit(name)
        self.name.setToolTip('a letter, then letters and digits: it prefixes every script, SHM and session')
        self.name.textChanged.connect(self.refresh)
        pf.addRow('name', self.name)
        folder_row = QHBoxLayout()
        self.folder = QLineEdit(folder)                  # ~ is expanded when used
        self.folder.textChanged.connect(self.refresh)
        browse = QPushButton('…')
        browse.setFixedWidth(32)
        browse.clicked.connect(self.browse)
        folder_row.addWidget(self.folder)
        folder_row.addWidget(browse)
        pf.addRow('in folder', folder_row)
        self.twin = QCheckBox('with the OOPAO twin (simulated bench, in the project)')
        self.twin.setChecked(True)
        self.twin.toggled.connect(self.refresh)
        pf.addRow('', self.twin)
        self.oopao = QLabel()
        self.oopaoButton = QPushButton('Install OOPAO (pip install oopao)')
        self.oopaoButton.clicked.connect(lambda: self.run(['python3', '-m', 'pip', 'install', 'oopao'], 'oopao'))
        orow = QHBoxLayout()
        orow.addWidget(self.oopao)
        orow.addWidget(self.oopaoButton)
        orow.addStretch()
        pf.addRow('', orow)
        lv.addWidget(proj)

        self.form_box = QGroupBox('Configuration')
        self.form = QFormLayout(self.form_box)
        lv.addWidget(self.form_box)
        lv.addStretch()
        split.addWidget(left)

        # right: the YAML, as it will be written
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(QLabel('The configuration (YAML), as it will be written: edit the fields, or here'))
        self.yaml = QPlainTextEdit()
        mono = QFont('monospace')
        mono.setStyleHint(QFont.TypeWriter)
        self.yaml.setFont(mono)
        self.yaml.setLineWrapMode(QPlainTextEdit.NoWrap)
        rv.addWidget(self.yaml, 1)
        split.addWidget(right)
        split.setSizes([430, 560])

        # the steps
        steps = QHBoxLayout()
        self.createButton = self.step_button('1. Create the project', self.create)
        self.buildButton = self.step_button('2. Build and install', self.build)
        self.launchButton = self.step_button('3. Open the launchpad', self.launch)
        for b in (self.createButton, self.buildButton, self.launchButton):
            steps.addWidget(b)
        outer.addLayout(steps)
        self.target = QLabel()
        self.target.setStyleSheet('color:#888888;')
        outer.addWidget(self.target)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setFixedHeight(170)
        self.log.setFont(mono)
        outer.addWidget(self.log)

        self.done = set()                 # the steps that succeeded for this project
        self.type_changed()

    # --- building blocks ------------------------------------------------------------------
    def step_button(self, label, slot):
        b = QPushButton(label)
        b.setProperty('step', True)
        b.clicked.connect(slot)
        return b

    def say(self, text):
        self.log.appendPlainText(text.rstrip())

    def browse(self):
        d = QFileDialog.getExistingDirectory(self, 'Parent folder of the project', os.path.expanduser(self.folder.text()))
        if d:
            self.folder.setText(d)

    def wfs_type(self):
        return TYPES[self.type.currentIndex()][1]

    def output(self):
        return os.path.join(os.path.expanduser(self.folder.text().strip()), self.name.text().strip())

    # --- the form ---------------------------------------------------------------------------
    def type_changed(self, *_):
        self.example = example(self.wfs_type())
        import yaml
        defaults = yaml.safe_load(self.example)
        while self.form.rowCount():
            self.form.removeRow(0)
        self.widgets = {}
        for section, key, label, kind, rng, tip in FIELDS[self.wfs_type()] + COMMON:
            node = defaults
            for part in section.split('.'):
                node = node.get(part, {}) if isinstance(node, dict) else {}
            value = node.get(key) if isinstance(node, dict) else None
            if kind == 'int':
                w = QSpinBox()
                w.setRange(*rng)
                w.setValue(int(value or 0))
                w.valueChanged.connect(self.refresh)
            elif kind == 'float':
                w = QDoubleSpinBox()
                w.setRange(*rng)
                w.setDecimals(4 if rng[1] <= 2 else 1)
                w.setSingleStep(0.01 if rng[1] <= 2 else 1.0)
                w.setValue(float(value or 0))
                w.valueChanged.connect(self.refresh)
            else:
                w = QLineEdit(str(value or ''))
                w.setPlaceholderText('none')
                w.textChanged.connect(self.refresh)
            w.setToolTip(tip)
            self.form.addRow(label, w)
            self.widgets[f'{section}.{key}'] = (w, kind)
        self.refresh()

    def values(self):
        out = {'project.name': self.name.text().strip()}
        for full, (w, kind) in self.widgets.items():
            out[full] = w.value() if kind in ('int', 'float') else w.text().strip()
        return out

    def refresh(self, *_):
        """The YAML from the form, then the steps' state."""
        self.yaml.setPlainText(render(self.example, self.values()))
        self.state()

    def state(self):
        """The steps' state, OOPAO's (the YAML, perhaps edited by hand, is left alone)."""
        out = self.output()
        name_ok = re.match(r'^[A-Za-z][A-Za-z0-9]*$', self.name.text().strip()) is not None
        exists = os.path.isdir(out) and bool(os.listdir(out))
        self.done = {s for s in self.done if exists}
        installed = os.path.isfile(os.path.join(os.getenv('DAOROOT', ''), 'bin', self.name.text().strip()))
        self.createButton.setEnabled(name_ok and not exists)
        self.buildButton.setEnabled(exists and os.path.isfile(os.path.join(out, 'wscript')))
        self.launchButton.setEnabled(exists and installed)   # its launchpad, installed by step 2
        shown = os.path.join(self.folder.text().strip(), self.name.text().strip())
        project = os.path.isfile(os.path.join(out, 'wscript'))
        if not name_ok:
            why, color = 'the name: a letter, then letters and digits', '#e05050'
        elif exists and installed:
            why, color = (f'{shown} already exists and is installed: open its launchpad (step 3), '
                          'or choose another name or folder for a new project'), '#e0a030'
        elif exists and project:
            why, color = (f'{shown} already exists: build and install it (step 2), or choose another name '
                          'or folder for a new project (step 1 never writes into an existing project)'), '#e0a030'
        elif exists:
            why, color = (f'{shown} already exists and is not empty (not a project): choose another '
                          'name or folder (step 1 needs a new or empty folder)'), '#e05050'
        else:
            why, color = f'the project will be created in {shown}', '#888888'
        self.target.setText(why)
        self.target.setWordWrap(True)
        self.target.setStyleSheet(f'color:{color};')
        self.createButton.setToolTip('' if self.createButton.isEnabled() else why)
        self.name.setStyleSheet('' if name_ok and not exists else f'border:1px solid {color};')
        found = oopao_found() if self.twin.isChecked() else None
        self.oopao.setText('' if found is None else ('OOPAO found: the twin can run' if found
                                                      else 'OOPAO missing: the twin will not run'))
        self.oopao.setStyleSheet('color:#3fae63;' if found else 'color:#e0a030;')
        self.oopaoButton.setVisible(found is False)

    # --- the steps ---------------------------------------------------------------------------
    def run(self, cmd, step, cwd=None, shell=False):
        if self.proc is not None and self.proc.state() != QProcess.NotRunning:
            self.say('busy: wait for the step running to finish')
            return
        self.say(('$ ' + cmd if shell else '$ ' + ' '.join(cmd)) + (f'    (in {cwd})' if cwd else ''))
        p = QProcess(self)
        p.setProcessChannelMode(QProcess.MergedChannels)
        if cwd:
            p.setWorkingDirectory(cwd)
        p.readyReadStandardOutput.connect(lambda: self.say(bytes(p.readAllStandardOutput()).decode(errors='replace')))
        p.finished.connect(lambda code, _s: self.finished(step, code))
        if shell:
            p.start('bash', ['-c', cmd])
        else:
            p.start(cmd[0], cmd[1:])
        self.proc = p
        for b in (self.createButton, self.buildButton, self.launchButton):
            b.setEnabled(False)

    def finished(self, step, code):
        self.say(f'[{step}: {"done" if code == 0 else f"failed, exit {code}"}]')
        if code == 0:
            self.done.add(step)
        self.state()

    def create(self):
        os.makedirs(os.path.expanduser(self.folder.text().strip()), exist_ok=True)
        cfg = os.path.join(os.path.expanduser(self.folder.text().strip()), f'{self.name.text().strip()}.yaml')
        with open(cfg, 'w') as f:
            f.write(self.yaml.toPlainText())
        self.say(f'wrote {cfg}')
        cmd = generator() + [cfg, '-o', self.output(), '--no-install'] + ([] if self.twin.isChecked() else ['--no-twin'])
        self.run(cmd, 'create')

    def build(self):
        if not os.getenv('DAOROOT'):
            self.say('DAOROOT is not set: source the DAO environment (env.sh) first')
            return
        self.run('waf configure --prefix="$DAOROOT" && waf install', 'build', cwd=self.output(), shell=True)

    def launch(self):
        name = os.path.join(os.getenv('DAOROOT', ''), 'bin', self.name.text().strip())
        subprocess.Popen([name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        self.say(f'$ {name}    (the launchpad, detached)')


def main():
    import argparse
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="examples:\n"
               "  daoNewPipelineGui.py\n"
               "  daoNewPipelineGui.py -o ~/aos --name shTest\n"
               "  daoNewPipelineGui.py --folder /opt/projects --name pyrBench\n")
    ap.add_argument('-o', '--folder', default='~/dev', help='the folder the project goes in (default ~/dev)')
    ap.add_argument('--name', default='myAos', help='the project name (default myAos)')
    a = ap.parse_args()
    app = QApplication(sys.argv[:1])
    if set_dao_icon:
        set_dao_icon(app)
    win = NewPipelineGui(a.folder, a.name)
    win.resize(1020, 860)
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
