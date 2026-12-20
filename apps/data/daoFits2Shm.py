#!/usr/bin/env python3
"""Play a FITS cube (ny, nx, nframes) into a SHM in a loop: creates the SHM
from the first frame, then writes frame k, sleeps <pause> s, and repeats
forever. Runs with nice 10 until Ctrl-C.

examples:
  daoFits2Shm.py -f cube.fits -s /tmp/test.im.shm
  daoFits2Shm.py -f turbulence.fits -s /tmp/phase.im.shm -p 0.01
"""

import argparse
import sys
import time


def main(argv=None):
    """Parse the command line and play the cube into the SHM."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-f", "--fits", default="test.fits",
                        help="FITS cube, last axis = frames (default: %(default)s)")
    parser.add_argument("-s", "--shm", default="/tmp/test.im.shm",
                        help="SHM to create/write (default: %(default)s)")
    parser.add_argument("-p", "--pause", type=float, default=0.1,
                        help="pause between frames in s (default: %(default)s)")
    args = parser.parse_args(argv)

    import os
    import numpy as np
    from astropy.io import fits
    import dao
    os.nice(10)
    print('Fits to shm tool.')

    data = fits.getdata(args.fits)
    shm = dao.shm(args.shm, data[:, :, 0])

    while 1:
        for k in range(data.shape[2]):
            sys.stdout.write(f"\rwriting image {k}/{data.shape[2]}")
            sys.stdout.flush()
            shm.set_data(np.copy(data[:, :, k]))
            time.sleep(args.pause)


if __name__ == '__main__':
    sys.exit(main())
