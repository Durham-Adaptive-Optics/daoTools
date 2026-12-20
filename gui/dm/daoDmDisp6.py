#!/usr/bin/env python3

from PyQt5.uic import loadUiType
import sys
from PyQt5 import QtCore
from PyQt5.QtWidgets import QApplication
from PyQt5.QtGui import QIcon
import numpy as np
import pyqtgraph as pg
import dao
import os

path = os.getenv('DAOROOT') + '/data/'
Ui_MainWindow, QMainWindow = loadUiType(os.path.join(path, 'daoDmDisp6.ui'))


def make_stylesheet(light):
    if light:
        return """
            QMainWindow, QWidget { background-color: #f0f0f0; color: #000000; }
            QPushButton {
                background-color: #e0e0e0; color: #000000;
                border: 1px solid #aaa; padding: 4px 8px; border-radius: 3px;
            }
            QPushButton:hover   { background-color: #d0d0d0; }
            QPushButton:pressed { background-color: #bbb; }
            QCheckBox, QLabel   { color: #000000; }
            QDoubleSpinBox, QComboBox {
                background-color: #ffffff; color: #000000; border: 1px solid #aaa;
            }
        """
    else:
        return """
            QMainWindow, QWidget { background-color: #1e1e1e; color: #cccccc; }
            QPushButton {
                background-color: #3a3a3a; color: #cccccc;
                border: 1px solid #555; padding: 4px 8px; border-radius: 3px;
            }
            QPushButton:hover   { background-color: #4a4a4a; }
            QPushButton:pressed { background-color: #555; }
            QCheckBox, QLabel   { color: #cccccc; }
            QCheckBox::indicator { width: 14px; height: 14px; }
            QCheckBox::indicator:unchecked { background-color: #aaaaaa; border: 1px solid #ccc; }
            QDoubleSpinBox, QComboBox {
                background-color: #3a3a3a; color: #cccccc; border: 1px solid #555;
            }
        """


class Main(QMainWindow, Ui_MainWindow):
    def __init__(self, name, mapName):
        super(Main, self).__init__()
        self.setupUi(self)
        self.scale = 1000

        self.shmdm  = dao.shm(f'/tmp/{name}.im.shm')
        self.shmdm1 = dao.shm(f'/tmp/{name}00.im.shm')
        self.shmdm2 = dao.shm(f'/tmp/{name}01.im.shm')
        self.shmdm3 = dao.shm(f'/tmp/{name}02.im.shm')
        self.shmdm4 = dao.shm(f'/tmp/{name}03.im.shm')
        self.shmdm5 = dao.shm(f'/tmp/{name}04.im.shm')
        self.shmdm6 = dao.shm(f'/tmp/{name}05.im.shm')
        self.map    = dao.shm(f'/tmp/{mapName}.im.shm')

        self.dmMask = self.map.get_data()
        self.active = self.dmMask == 1
        # combined stream first, then channels 00..05
        self.streams = [self.shmdm, self.shmdm1, self.shmdm2, self.shmdm3,
                        self.shmdm4, self.shmdm5, self.shmdm6]
        self.dm_arrays = [self.dmMask.astype(np.float32) for _ in self.streams]
        self.dmM = self.dm_arrays[0]
        for stream, data in zip(self.streams, self.dm_arrays):
            data[self.active] = stream.get_data()[:, 0]

        for vb_name, gv_name in [('vb',  'graphicsView'),
                                  ('vb1', 'graphicsView_1'),
                                  ('vb2', 'graphicsView_2'),
                                  ('vb3', 'graphicsView_3'),
                                  ('vb4', 'graphicsView_4'),
                                  ('vb5', 'graphicsView_5'),
                                  ('vb6', 'graphicsView_6')]:
            gv = getattr(self, gv_name)
            vb = pg.ViewBox()
            vb.setAspectLocked(True)
            vb.setDefaultPadding(0)
            vb.setBorder(None)
            gv.setCentralItem(vb)
            setattr(self, vb_name, vb)

        for img_name in ('img', 'img1', 'img2', 'img3', 'img4', 'img5', 'img6'):
            img = pg.ImageItem()
            getattr(self, 'vb' + img_name[3:]).addItem(img)
            setattr(self, img_name, img)

        self.images = [self.img, self.img1, self.img2, self.img3,
                       self.img4, self.img5, self.img6]
        for img, data in zip(self.images, self.dm_arrays):
            img.setImage(data)

        self.pushButton.toggle()
        self.pushButton.clicked.connect(self.ResetAll)

        # last counter seen per stream: only streams whose counter moved are redrawn
        self.lastCnt = [s.get_counter() for s in self.streams]
        self.timer  = QtCore.QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.Update)

    def Start(self):
        self.timer.start()

    def Stop(self):
        self.timer.stop()

    def ResetAll(self):
        zeroCmd = self.shmdm.get_data() * 0
        for s in (self.shmdm, self.shmdm1, self.shmdm2, self.shmdm3, self.shmdm4, self.shmdm5, self.shmdm6):
            s.set_data(zeroCmd)

    @QtCore.pyqtSlot()
    def Update(self):
        """Redraw the streams whose counter changed since the last tick."""
        for i, (stream, data, img) in enumerate(zip(self.streams, self.dm_arrays, self.images)):
            cnt = stream.get_counter()
            if cnt == self.lastCnt[i]:
                continue
            self.lastCnt[i] = cnt
            data[self.active] = stream.get_data()[:, 0]
            img.setImage(data)
            if i == 0:
                self.minLabel.setText(str(np.min(self.dmM)))
                self.maxLabel.setText(str(np.max(self.dmM)))


def parse_args(argv=None):
    """Parse the command line (options kept from the former getopt version)."""
    import argparse
    parser = argparse.ArgumentParser(
        prog='daoDmDisp6.py',
        description='Display a DM combined command and its 6 channels '
                    '(<name>00..<name>05) through the actuator map.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='examples:\n'
               '  daoDmDisp6.py\n'
               '  daoDmDisp6.py -s dmCmd -m dmMap\n'
               '  daoDmDisp6.py --name dm2Cmd --map dm2Map --light\n')
    parser.add_argument('-s', '--name', default='dmCmd', help='DM command stream name (default: dmCmd)')
    parser.add_argument('-m', '--map', default='dmMap', help='actuator map stream name (default: dmMap)')
    parser.add_argument('--light', action='store_true', help='use the light theme')
    return parser.parse_args(argv)


if __name__ == '__main__':
    args = parse_args()
    name, mapName, light = args.name, args.map, args.light

    if light:
        pg.setConfigOption('background', '#f0f0f0')
        pg.setConfigOption('foreground', '#000000')
    else:
        pg.setConfigOption('background', '#1e1e1e')
        pg.setConfigOption('foreground', '#cccccc')

    app = QApplication([])
    # dao logo in the window's title bar
    logo = os.path.join(os.getenv('DAOROOT', ''), 'data', 'daoLogo.png')
    if os.path.exists(logo):
        app.setWindowIcon(QIcon(logo))
    app.setStyleSheet(make_stylesheet(light))

    main = Main(name, mapName)
    main.setWindowTitle(name)
    main.show()
    main.Start()
    sys.exit(app.exec_())