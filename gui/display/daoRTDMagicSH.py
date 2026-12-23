#!/usr/bin/env python3
"""
daoRTDMagicSH.py: magicplot (pyqtgraph) Shack-Hartmann image display

Shows a 2-D SHM image and overlays the sub-aperture grid read from a second
SHM (one row per sub-aperture: x, y, width, height). Background threads poll
the SHM counters and only send data to the GUI thread when a new frame was
written: the image at --refresh Hz (at most 50), the sub-aperture grid at
most at 10 Hz. All Qt items are updated in the GUI thread.
"""

import os
import daoShm
import magicplot
import time
import argparse

from PyQt5 import QtCore
from PyQt5.QtGui import QIcon

GRID_PERIOD = 0.1  # s, the sub-aperture grid is refreshed at most at 10 Hz


class UpdateThread_Image(QtCore.QThread):
    """
    QThread polling the image SHM counter; emits the newest frame when it changed.
    """
    # Create signals:
    # (a) for updating the plot when new data arrives:
    updateSignal       = QtCore.pyqtSignal(object)

    def __init__(self, shm_filename, shm_slopes=None, sub_ap=None, refresh=10):
        super(UpdateThread_Image, self).__init__()
        self.shm_filename = shm_filename
        self.shm = daoShm.shm(self.shm_filename)

        # optional slopes SHM (opened only when given and ready)
        self.shm_slopes_file = shm_slopes
        self.sub_ap_shm = sub_ap
        self.slopes = None
        if self.shm_slopes_file is not None and daoShm.shm_info(self.shm_slopes_file) is not None:
            self.slopes = daoShm.shm(self.shm_slopes_file)

        self.refresh = refresh
        self.updateTime = 1/refresh
        self.counter = self.shm.get_counter()
        self.lastCounter = None  # first loop sends the current frame
        self.newCounter = 0
        self.cycles = 0
        self.maxCycles = max(1, int(refresh))
        self.running = True

    def stop(self):
        """
        Ask the polling loop to end and wait for it
        """
        self.running = False
        self.wait()

    # This function is called when you say "updateThread.start()":
    def run(self):
        while self.running:
            self.newCounter = self.shm.get_counter()
            # only read and send a frame when a new one was written
            if self.newCounter != self.lastCounter:
                self.lastCounter = self.newCounter
                self.emitUpdateSignal(self.shm.get_data())
            time.sleep(self.updateTime)
            diff = self.newCounter - self.counter
            if(self.cycles >= self.maxCycles):
                frameRate = diff/ (self.updateTime*self.cycles)
                print(f"display@ {self.refresh:0.2f} Hz reception@ {frameRate:0.2f} Hz", end="\r")
                self.counter = self.newCounter
                self.cycles = 0
            else:
                self.cycles+=1

    def emitUpdateSignal(self, data):
        """
        Emit the signal saying that new data is ready, and pass the data to the
        slot that is connected to this signal (runs in the GUI thread).
        """
        self.updateSignal.emit(data)


class UpdateThread_subApGrid(QtCore.QThread):
    """
    QThread polling the sub-aperture map SHM counter (at most 10 Hz); emits the
    map when it changed. The rectangles are drawn by SubApGrid in the GUI thread.
    """
    updateSignal       = QtCore.pyqtSignal(object)

    def __init__(self, shm_filename):
        super(UpdateThread_subApGrid, self).__init__()
        self.shm_filename = shm_filename
        self.shm = daoShm.shm(self.shm_filename)
        self.lastCounter = None  # first loop sends the current map
        self.running = True

    def stop(self):
        """
        Ask the polling loop to end and wait for it
        """
        self.running = False
        self.wait()

    # This function is called when you say "updateThread.start()":
    def run(self):
        while self.running:
            cnt = self.shm.get_counter()
            if cnt != self.lastCounter:
                self.lastCounter = cnt
                self.updateSignal.emit(self.shm.get_data())
            time.sleep(GRID_PERIOD)


class SubApGrid(QtCore.QObject):
    """
    Owns the sub-aperture rectangles of a MagicPlot; updated in the GUI thread.
    """

    def __init__(self, plot):
        super(SubApGrid, self).__init__()
        self.plot = plot
        self.rects = []

    def update(self, subApMap):
        """
        Slot: create the rectangles on the first map, move them afterwards.

        Args:
            subApMap: array, one row (x, y, width, height) per sub-aperture
        """
        for t, i in enumerate(subApMap):
            if t < len(self.rects):
                self.rects[t].setRect(i[0], i[1], i[2], i[3])
            else:
                self.rects.append(self.plot.addRect(i[0], i[1], i[2], i[3]))


if __name__=="__main__":
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''examples:
  daoRTDMagicSH.py
  daoRTDMagicSH.py -f /tmp/wfsImage.im.shm -m /tmp/subApMap.im.shm
  daoRTDMagicSH.py -f /tmp/image.im.shm -m /tmp/subAp.im.shm -r 5
''')
    parser.add_argument('-f', '--filename',
                        dest='shm_filename',
                        default='/tmp/image.im.shm',
                        help='SHM image to display (default: %(default)s)')
    parser.add_argument('-m', '--filename_sub_ap_map',
                        dest='shm_filename_subs',
                        default='/tmp/subAp.im.shm',
                        help='sub-aperture map SHM, rows x, y, width, height (default: %(default)s)')
    parser.add_argument('-s', '--slopes',
                        dest='slopes_filename',
                        default='/tmp/slopes.im.shm',
                        help='slopes SHM (default: %(default)s, not displayed yet)')
    parser.add_argument('-r', '--refresh',
                        dest='refresh',
                        default='20',
                        help='How often to update the image in Hz, at most 50 (default: %(default)s)')
    args = parser.parse_args()
    args.refresh = min(max(float(args.refresh), 0.1), 50.0)

    shm_filename = str(args.shm_filename).strip()
    shm_filename_subs = args.shm_filename_subs
    print(f"SHM_image:{shm_filename}@{args.refresh} Hz")
    if(shm_filename_subs is not None):
        print(f"SubApMap:{shm_filename_subs}")

    # check it exists and is a ready dao SHM (header read, nothing opened)
    if daoShm.shm_info(shm_filename) is None:
        print("Error: File does not exist, unable to read from.")
        print(f"       Could not open {shm_filename}")
        exit()

    if(shm_filename_subs is not None):
        if daoShm.shm_info(shm_filename_subs) is None:
            print("Error: File does not exist, unable to read from.")
            print(f"       Could not open {shm_filename_subs}")
            exit()

    app = magicplot.pyqtgraph.mkQApp()
    # dao logo in the window's title bar
    logo = os.path.join(os.getenv('DAOROOT', ''), 'data', 'daoLogo.png')
    if os.path.exists(logo):
        app.setWindowIcon(QIcon(logo))
    plt = magicplot.MagicPlot()
    im = plt.getImageItem()
    plt.show()
    t = UpdateThread_Image(shm_filename, refresh=args.refresh)
    t.updateSignal.connect(im.setData)
    t.start()
    t2 = None
    if shm_filename_subs is not None:
        grid = SubApGrid(plt)
        t2 = UpdateThread_subApGrid(shm_filename_subs)
        t2.updateSignal.connect(grid.update)
        t2.start()

    app.exec_()
    t.stop()
    if t2 is not None:
        t2.stop()
