#!/usr/bin/env python3
"""
daoShRTD.py: matplotlib Shack-Hartmann display

Left: the WFS image with the reference (+, green) and measured (., red)
spot positions. Right: the sub-aperture intensity map (third quarter of the
centroid vector) placed on the pupil mask.

The centroid vector holds 4 blocks of nCent values (x, y, intensity, ...),
the reference vector x then y. The pupil mask is read once. The display is
light: it is only redrawn when the image or centroid counter changed.
"""

import argparse
import time

import numpy as np
import dao
import matplotlib.pyplot as plt

MAX_RATE = 50.0  # Hz, upper bound of the display refresh


def parseArgs():
    '''
    Parse the command line (argparse, -h/--help exit before any SHM is opened)
    '''
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''examples:
  daoShRTD.py
  daoShRTD.py -i /tmp/wfsImage.im.shm -c /tmp/centroids.im.shm
  daoShRTD.py -i /tmp/image.im.shm -c /tmp/centroids.im.shm -r /tmp/references.im.shm -p /tmp/pupMask1.im.shm --rate 5
''')
    parser.add_argument('-i', '--shmimName', default='/tmp/image.im.shm',
                        help='WFS image SHM (default: %(default)s)')
    parser.add_argument('-c', '--shmcentName', default='/tmp/centroids.im.shm',
                        help='centroids SHM (default: %(default)s)')
    parser.add_argument('-r', '--shmrefName', default='/tmp/references.im.shm',
                        help='reference positions SHM (default: %(default)s)')
    parser.add_argument('-p', '--shmpupName', default='/tmp/pupMask1.im.shm',
                        help='pupil mask SHM, read once (default: %(default)s)')
    parser.add_argument('--rate', type=float, default=10.0,
                        help='display refresh in Hz, at most 50 (default: %(default)s)')
    args = parser.parse_args()
    args.rate = min(max(args.rate, 0.1), MAX_RATE)
    return args


if __name__ == '__main__':
    args = parseArgs()
    print(args.shmimName)
    print(args.shmcentName)
    print(args.shmrefName)
    shmim = dao.shm(args.shmimName)
    shmcent = dao.shm(args.shmcentName)
    shmref = dao.shm(args.shmrefName)
    shmpup = dao.shm(args.shmpupName)
    pup = shmpup.get_data()
    pupOn = pup == 1
    intMap = np.zeros(pup.shape)
    cent = shmcent.get_data()
    nCent = cent.shape[0] // 4

    plt.ion()
    fig, ax = plt.subplots(1, 2)
    im = shmim.get_data()
    iref = ax[0].imshow(im, cmap='gray')
    tref = ax[0].set_title(str(im.max()))
    cref = shmref.get_data()
    crefh, = ax[0].plot(cref[:nCent, :], cref[nCent:2 * nCent, :], '+g')
    centh, = ax[0].plot(cref[:nCent, :] + cent[:nCent, :],
                        cref[nCent:2 * nCent, :] + cent[nCent:2 * nCent, :], '.r')
    intMap[pupOn] = cent[2 * nCent:3 * nCent, 0]
    intref = ax[1].imshow(intMap, cmap='gray')

    period = 1.0 / args.rate
    last = None
    while True:
        cnts = (shmim.get_counter(), shmcent.get_counter(), shmref.get_counter())
        if cnts != last:
            if last is None or cnts[2] != last[2]:
                cref = shmref.get_data()
                crefh.set_data(cref[:nCent, :], cref[nCent:2 * nCent, :])
            last = cnts
            cent = shmcent.get_data()
            im = shmim.get_data()
            iref.set_data(im)
            tref.set_text(str(im.max()))
            centh.set_data(cref[:nCent, :] + cent[:nCent, :],
                           cref[nCent:2 * nCent, :] + cent[nCent:2 * nCent, :])
            intMap[pupOn] = cent[2 * nCent:3 * nCent, 0]
            intref.set_data(intMap)
            fig.canvas.draw()
        fig.canvas.flush_events()
        time.sleep(period)
