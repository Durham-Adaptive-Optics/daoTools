#!/usr/bin/env python3
"""
daoBarRTD.py: matplotlib bar chart of a SHM (flattened)

Press 'q' in the window or close it to quit.

The display is light: the SHM counter (cnt0) is polled at --rate Hz and the
figure is only redrawn when a new frame was written.
"""

import argparse
import sys
import time

import numpy as np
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
  daoBarRTD.py -s /tmp/modes.im.shm
  daoBarRTD.py --shmimName /tmp/dmCmd.im.shm --rate 5
''')
    parser.add_argument('-s', '--shmimName', '--shm', dest='shmimName',
                        default='test.im.sh', help='SHM to display (default: %(default)s)')
    parser.add_argument('-r', '--rate', type=float, default=10.0,
                        help='display refresh in Hz, at most 50 (default: %(default)s)')
    args = parser.parse_args()
    args.rate = min(max(args.rate, 0.1), MAX_RATE)
    return args


if __name__ == '__main__':
    args = parseArgs()
    shmimName = args.shmimName
    shm = dao.shm(shmimName)

    plt.ion()
    fig = plt.figure(shmimName[5:])
    fig.canvas.mpl_connect('key_press_event', press)
    fig.canvas.mpl_connect('close_event', winClose)
    ax = fig.add_subplot(111)

    data = shm.get_data().flatten()
    bars = ax.bar(np.arange(len(data)), data, color='blue')
    plt.title('press \'q\' to close')
    plt.xlabel('Index')
    plt.ylabel('Value')
    plt.tight_layout()
    plt.show()

    period = 1.0 / args.rate
    lastCnt = shm.get_counter()
    while True:
        cnt = shm.get_counter()
        if cnt != lastCnt:
            lastCnt = cnt
            data = shm.get_data().flatten()
            for bar, h in zip(bars, data):
                bar.set_height(h)
            fig.canvas.draw()
        fig.canvas.flush_events()
        time.sleep(period)
