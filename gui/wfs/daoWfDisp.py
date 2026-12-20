#!/usr/bin/env python3
"""
Display a wavefront SHM scattered into a 2D map (map pixels == 1 receive
the wavefront values, in order).

The image is only rebuilt when the wavefront counter moves.
"""

from PyQt5.uic import loadUiType
import sys
import argparse
from PyQt5 import QtCore
from PyQt5.QtWidgets import QApplication
from PyQt5.QtGui import QIcon
import numpy as np
import pyqtgraph as pg
import time
import os

import dao

# get the directory of ui files
path = os.getenv('DAOROOT')+'/data/'
Ui_MainWindow, QMainWindow = loadUiType(os.path.join(path,'daoImDisp.ui'))

class Main(QMainWindow, Ui_MainWindow):
    def __init__(self, shmimName, shmmapName):
        super(Main, self).__init__()
        self.setupUi(self)
        self.vb = pg.ViewBox()
        self.graphicsView.setCentralItem(self.vb)
        self.vb.setAspectLocked()
        self.img = pg.ImageItem()
        #self.img.setLevels([0, 100])
        self.vb.addItem(self.img)
        # Contrast/color control
        self.hist = pg.HistogramLUTItem()
        self.hist.setImageItem(self.img)
        self.graphicsView_2.setCentralItem(self.hist)        

        self.hist.vb.setMouseEnabled(y=False)  # Disable auto-scaling

        # Create SHM object
        self.shmim = dao.shm(shmimName)
        self.shmmap = dao.shm(shmmapName)
        # set display according to SHM size
        size = self.shmmap.get_meta_data()['size']
        self.vb.setRange(QtCore.QRectF(0, 0, size[0], size[1]))
        # Get first image
        im = self.shmim.get_data()
        self.map = self.shmmap.get_data()
        self.imM=np.copy(self.map).astype(np.float32)
        self.active = self.map == 1
        self.imM[self.active]=im.flatten()
        self.img.setImage(self.imM)
        # save first counter (also the last rendered one)
        self.imCnt1 = self.shmim.get_counter()
        self.lastCnt = self.imCnt1
        # Create QT timer to update display
        self.timer  = QtCore.QTimer(self)
        # Throw event timeout with an interval of 50 milliseconds
        self.timer.setInterval(100) 
        # each time timer counts done call self.Update
        self.timer.timeout.connect(self.Update) 
        # Create callback to on/off checkbox
        self.checkBox1.setCheckState(False)
        self.checkBox1.clicked.connect(self.CheckBox1CB)
        # save initial time for frequency disply purpose
        self.t1=time.time()
        self.log=False

    def CheckBox1CB(self):
        """ Check Box callback """
        self.log = self.checkBox1.isChecked()
        self.lastCnt = None  # redraw with the new scale at the next tick

    def Start(self):
        """ Start timer """
        self.timer.start()

    def Stop(self):
        """ Stop timer """
        self.timer.stop()

    @QtCore.pyqtSlot()
    def Update(self):
        """ Update the GUI: rebuild the image only when the counter moved """
        cnt = self.shmim.get_counter()
        if cnt != self.lastCnt:
            self.lastCnt = cnt
            im = self.shmim.get_data()
            if self.log:
                im = np.log(im)
            self.imM[self.active] = im.flatten().astype(np.float32)
            self.img.setImage(self.imM)
        # get the counter
        self.imCnt2 = self.shmim.get_counter()
        self.t2 = time.time()
        ellapsedTime = self.t2-self.t1
        nbImage = self.imCnt2-self.imCnt1
        # display frequency
        self.freqLabel.setText(str('%.2f Hz' %(nbImage/ellapsedTime)))
        self.t1 = self.t2
        self.imCnt1 = self.imCnt2


def parse_args(argv=None):
    """Parse the command line (options kept from the former getopt version)."""
    parser = argparse.ArgumentParser(
        prog='daoWfDisp.py', description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='examples:\n'
               '  daoWfDisp.py\n'
               '  daoWfDisp.py -s /tmp/wavefront.im.shm -m /tmp/wfMap.im.shm\n'
               '  daoWfDisp.py --shm /tmp/residual.im.shm --map /tmp/pupilMap.im.shm\n')
    parser.add_argument('-s', '--shm', '--shmimName', dest='shm', default='/tmp/image.im.shm',
                        help='wavefront SHM (default: %(default)s)')
    parser.add_argument('-m', '--map', '--mapName', dest='map', default='/tmp/map.im.shm',
                        help='map SHM (default: %(default)s)')
    return parser.parse_args(argv)


if __name__ == '__main__':
    args = parse_args()
    shmimName, shmmapName = args.shm, args.map
    app = QApplication([])
    # dao logo in the window's title bar
    logo = os.path.join(os.getenv('DAOROOT', ''), 'data', 'daoLogo.png')
    if os.path.exists(logo):
        app.setWindowIcon(QIcon(logo))
    main = Main(shmimName, shmmapName)
    main.setWindowTitle(shmimName)
    main.show()
    main.Start()
    sys.exit(app.exec_())

