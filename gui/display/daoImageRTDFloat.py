#!/usr/bin/env python3
"""
daoImageRTDFloat.py: matplotlib image display of a 2-D float SHM

Pixel [0,0] is zeroed and the colour scale is [0, max] of each frame.

The display is light: the SHM counter (cnt0) is polled at --rate Hz and the
figure is only redrawn when a new frame was written.
"""

import argparse
import sys
import time

import dao
import matplotlib
import matplotlib.pyplot as plt

matplotlib.rcParams['image.interpolation'] = 'None'

MAX_RATE = 50.0  # Hz, upper bound of the display refresh


def press(event):
    '''
    handles keyboard events, in case 'q' key is pressed, the program is terminated
    '''
    print('pressed: ', event.key)
    sys.stdout.flush()
    if event.key == 'q':
        print('terminating the program')
        sys.exit(0)


def winClose(ha):
    '''
    handles window close event, the program is terminated
    '''
    sys.stdout.flush()
    print('terminating the program')
    sys.exit(0)


def parseArgs():
    '''
    Parse the command line (argparse, -h/--help exit before any SHM is opened)
    '''
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''examples:
  daoImageRTDFloat.py -s /tmp/image.im.shm
  daoImageRTDFloat.py -s /tmp/residual.im.shm -a --rate 5
''')
    parser.add_argument('-s', '--shmimName', '--shm', dest='shmimName',
                        default='WFSim.im.sh', help='SHM to display (default: %(default)s)')
    parser.add_argument('-a', '--axisFlip', action='store_true',
                        help='swap the two image axes')
    parser.add_argument('-r', '--rate', type=float, default=10.0,
                        help='display refresh in Hz, at most 50 (default: %(default)s)')
    args = parser.parse_args()
    args.rate = min(max(args.rate, 0.1), MAX_RATE)
    return args


if __name__ == '__main__':
    args = parseArgs()
    shmimName = args.shmimName
    shm = dao.shm(shmimName)
    shape = shm.get_data().shape
    imageSizeX, imageSizeY = shape[0], shape[1]
    if args.axisFlip:
        imageSizeX, imageSizeY = shape[1], shape[0]

    def frame():
        '''
        Newest frame (get_data returns a copy), reshaped to the display size
        '''
        im = shm.get_data()
        im[0, 0] = 0
        return im.reshape((imageSizeX, imageSizeY))

    plt.ion()
    fig = plt.figure(shmimName[5:])
    fig.canvas.mpl_connect('close_event', winClose)
    ax = fig.add_subplot(111)
    a = plt.imshow(frame(), cmap='turbo')
    plt.title('press \'q\' to close')
    plt.colorbar()
    plt.tight_layout()
    plt.show()

    period = 1.0 / args.rate
    lastCnt = None
    while True:
        cnt = shm.get_counter()
        if cnt != lastCnt:
            lastCnt = cnt
            data = frame()
            a.set_data(data)
            a.set_clim(0, data.max())
            fig.canvas.draw()
        fig.canvas.flush_events()
        time.sleep(period)
