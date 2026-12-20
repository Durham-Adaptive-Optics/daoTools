#!/usr/bin/env python3
"""
daoRTDMagic.py: magicplot (pyqtgraph) real-time image display of a 2-D SHM

The image is rotated by 270 degrees and pixel [0,0] is zeroed. A background
thread polls the SHM counter at --refresh Hz (at most 50) and only sends a
frame to the GUI when a new one was written; the display and reception rates
are printed once per second.
"""

import os
import daoShm
import magicplot
import time
import numpy as np
import argparse
# from threading import Thread, Event

from PyQt5 import QtCore
from PyQt5.QtGui import QIcon


class UpdateThread(QtCore.QThread):
    """
    QThread to update plot. Taken from AOplot.
    """
    # Create signals:
    # (a) for updating the plot when new data arrives:
    updateSignal       = QtCore.pyqtSignal(object)

    def __init__(self, shm_filename, refresh=10):
        super(UpdateThread, self).__init__()
        self.shm_filename = shm_filename
        self.shm = daoShm.shm(self.shm_filename)
        self.refresh =refresh
        self.updateTime = 1/refresh
        self.counter = self.shm.get_counter()
        self.newCounter = 0
        self.cycles = 0
        self.maxCycles = max(1, int(refresh))
        self.lastCounter = None  # first loop sends the current frame
        self.running = True
        self.emitUpdateSignal(self.shm.get_data())

    def stop(self):
        """
        Ask the polling loop to end and wait for it
        """
        self.running = False
        self.wait()

    # This function is called when you say "updateThread.start()":
    def run(self):
        while self.running:
            time.sleep(self.updateTime)
            self.newCounter = self.shm.get_counter()
            # only read/convert/send a frame when a new one was written
            if self.newCounter != self.lastCounter:
                self.lastCounter = self.newCounter
                self.emitUpdateSignal(self.shm.get_data())
            diff = self.newCounter - self.counter
            if(self.cycles >= self.maxCycles):
                frameRate = diff/ (self.updateTime*self.cycles)
                print(f"display@ {self.refresh:0.2f} Hz reception@ {frameRate:0.2f} Hz", end="\r")
                self.counter = self.newCounter
                self.cycles = 0
            else:
                self.cycles+=1

    # This function is called by the RTC everytime new data is ready:
    def emitUpdateSignal(self, data ):
        """
        Emit the signal saying that new data is ready, and pass the data to the
        slot that is connected to this signal.

        Args:
            data : ["data", streamname, (data, frame time, frame number)]
                   this is the structure of a data package coming from darc

        Returns:
            nothing
        """
        data[0,0]=0
        self.updateSignal.emit(np.rot90(data, k=3))
 
if __name__=="__main__":
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''examples:
  daoRTDMagic.py
  daoRTDMagic.py -f /tmp/wfsImage.im.shm
  daoRTDMagic.py -f /tmp/image.im.shm -r 5
''')
    parser.add_argument('-f', '--filename',
                        dest='shm_filename',
                        default='/tmp/image.im.shm',
                        help='SHM file to display (default: %(default)s)')
    parser.add_argument('-r', '--refresh',
                        dest='refresh',
                        default='20',
                        help='How often to update the display in Hz, at most 50 (default: %(default)s)')
    args = parser.parse_args()
    args.refresh = min(max(float(args.refresh), 0.1), 50.0)

    shm_filename = str(args.shm_filename).strip()
    print(f"SHM_image:{shm_filename}@{args.refresh} Hz")

    # check if it exists and is a ready dao SHM (header read, nothing opened)
    if daoShm.shm_info(shm_filename) is None:
        print("Error: File does not exist, unable to read from.")
        print(f"       Could not open {shm_filename}")
        exit()

    app = magicplot.pyqtgraph.mkQApp()
    # dao logo in the window's title bar
    logo = os.path.join(os.getenv('DAOROOT', ''), 'data', 'daoLogo.png')
    if os.path.exists(logo):
        app.setWindowIcon(QIcon(logo))
    plt = magicplot.MagicPlot()
    im = plt.getImageItem()
    plt.show()
    t = UpdateThread(shm_filename, refresh=args.refresh)
    t.updateSignal.connect(im.setData)
    t.start()
    app.exec_()
    t.stop()
