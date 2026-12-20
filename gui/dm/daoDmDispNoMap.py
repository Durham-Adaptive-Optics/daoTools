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

path = os.getenv('DAOROOT')+'/data/'
Ui_MainWindow, QMainWindow = loadUiType(os.path.join(path,'daoDmDisp.ui'))

class Main(QMainWindow, Ui_MainWindow):
    def __init__(self, name, mapName):
        super(Main, self).__init__()
        self.setupUi(self)
        self.scale=1000
        # Create SHM object
        self.shmdm = dao.shm('/tmp/'+name+'.im.shm')
        self.shmdm1 = dao.shm('/tmp/'+name+'00.im.shm')
        self.shmdm2 = dao.shm('/tmp/'+name+'01.im.shm')
        self.shmdm3 = dao.shm('/tmp/'+name+'02.im.shm')
        self.shmdm4 = dao.shm('/tmp/'+name+'03.im.shm')
        # the map only gives the image shape: read its header, no need to open it
        mapInfo = dao.shm_info('/tmp/'+mapName+'.im.shm')
        if mapInfo is None:
            raise SystemExit('/tmp/'+mapName+'.im.shm: missing or not a ready dao SHM')
        self.dmMask = np.ones(mapInfo['shape'], dtype=mapInfo['dtype'])
        self.active = self.dmMask == 1
        # combined stream first, then channels 00..03
        self.streams = [self.shmdm, self.shmdm1, self.shmdm2, self.shmdm3, self.shmdm4]
        self.dm_arrays = [self.dmMask.astype(np.float32) for _ in self.streams]
        self.dmM = self.dm_arrays[0]
        # Get first image
        for stream, data in zip(self.streams, self.dm_arrays):
            data[self.active] = stream.get_data()[:, 0]

        self.vb = pg.ViewBox()
        self.graphicsView.setCentralItem(self.vb)
        self.img = pg.ImageItem()
        self.vb.addItem(self.img)
        self.vb.setAspectLocked(True)
        
        self.vb1 = pg.ViewBox()
        self.graphicsView_1.setCentralItem(self.vb1)
        self.img1 = pg.ImageItem()
        self.vb1.addItem(self.img1)
        self.vb1.setAspectLocked(True)

        self.vb2 = pg.ViewBox()
        self.graphicsView_2.setCentralItem(self.vb2)
        self.img2 = pg.ImageItem()
        self.vb2.addItem(self.img2)
        self.vb2.setAspectLocked(True)

        self.vb3 = pg.ViewBox()
        self.graphicsView_3.setCentralItem(self.vb3)
        self.img3 = pg.ImageItem()
        self.vb3.addItem(self.img3)
        self.vb3.setAspectLocked(True)

        self.vb4 = pg.ViewBox()
        self.graphicsView_4.setCentralItem(self.vb4)
        self.img4 = pg.ImageItem()
        self.vb4.addItem(self.img4)
        self.vb4.setAspectLocked(True)

        self.images = [self.img, self.img1, self.img2, self.img3, self.img4]
        for img, data in zip(self.images, self.dm_arrays):
            img.setImage(data)

        self.pushButton.toggle()
        self.pushButton.clicked.connect(self.ResetAll)
        # last counter seen per stream: only streams whose counter moved are redrawn
        self.lastCnt = [s.get_counter() for s in self.streams]
        # Create QT timer to update display (100 ms)
        self.timer  = QtCore.QTimer(self)
        self.timer.setInterval(100)
        # each time timer counts done call self.Update
        self.timer.timeout.connect(self.Update)

    def Start(self):
        """ Start timer """
        self.timer.start()

    def Stop(self):
        """ Stop timer """
        self.timer.stop()

    def ResetAll(self):
        zeroCmd = self.shmdm.get_data()*0;
        self.shmdm.set_data(zeroCmd)
        self.shmdm1.set_data(zeroCmd)
        self.shmdm2.set_data(zeroCmd)
        self.shmdm3.set_data(zeroCmd)
        self.shmdm4.set_data(zeroCmd)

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
        prog='daoDmDispNoMap.py',
        description='Display a DM combined command and its 4 channels '
                    '(<name>00..<name>03) without applying an actuator map '
                    '(the map stream only gives the image shape).',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='examples:\n'
               '  daoDmDispNoMap.py\n'
               '  daoDmDispNoMap.py -s dmCmd -m dmMap\n'
               '  daoDmDispNoMap.py --name dm2Cmd --map dm2Map\n')
    parser.add_argument('-s', '--name', default='dmCmd', help='DM command stream name (default: dmCmd)')
    parser.add_argument('-m', '--map', default='dmMap', help='map stream name, gives the shape (default: dmMap)')
    return parser.parse_args(argv)


if __name__ == '__main__':
    args = parse_args()
    name, mapName = args.name, args.map

    app = QApplication([])
    # dao logo in the window's title bar
    logo = os.path.join(os.getenv('DAOROOT', ''), 'data', 'daoLogo.png')
    if os.path.exists(logo):
        app.setWindowIcon(QIcon(logo))
    main = Main(name, mapName)
    main.setWindowTitle(''+name+'')
    main.show()
    main.Start()
    sys.exit(app.exec_())
