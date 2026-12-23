#!/usr/bin/env python3
"""Play a .npy cube (nframes, ny, nx) into a SHM in a loop: creates the SHM
from the first frame, then writes frame k, sleeps <pause> s, and repeats
forever. Runs with nice 10 until Ctrl-C.

examples:
  daoNpy2Shm.py -n cube.npy -s /tmp/test.im.shm
  daoNpy2Shm.py -n frames.npy -s /tmp/cam.im.shm -p 0.001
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
    parser.add_argument("-n", "--npy", default="test.npy",
                        help=".npy cube, first axis = frames (default: %(default)s)")
    parser.add_argument("-s", "--shm", default="/tmp/test.im.shm",
                        help="SHM to create/write (default: %(default)s)")
    parser.add_argument("-p", "--pause", type=float, default=0.1,
                        help="pause between frames in s (default: %(default)s)")
    args = parser.parse_args(argv)

    import os
    import numpy as np
    import dao
    os.nice(10)
    print('Npy to shm tool.')

    data = np.load(args.npy)
    shm = dao.shm(args.shm, data[0, :, :])

    while 1:
        for k in range(data.shape[0]):
            sys.stdout.write(f"\rwriting image {k}/{data.shape[0]}")
            sys.stdout.flush()
            shm.set_data(np.copy(data[k, :, :]))
            time.sleep(args.pause)


if __name__ == '__main__':
    sys.exit(main())
