#!/usr/bin/env python3
"""Average nFrame consecutive frames of a camera SHM (waiting for each new
frame) and write the mean into /tmp/<cam>Bg.im.shm (must exist; zeroed at the
start). The progress in percent is written to /tmp/<cam>BgPercent.im.shm.

examples:
  daoTakeBg.py /tmp/cam.im.shm 100
  daoTakeBg.py /tmp/sci.im.shm 1000
"""
import argparse
import sys


def main(argv=None):
    """Parse the command line and take the background."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("camShm", help="camera SHM")
    parser.add_argument("nFrame", type=int, help="number of frames to average")
    args = parser.parse_args(argv)

    import numpy as np
    import dao

    camShm = args.camShm
    nFrame = args.nFrame
    baseName = camShm.split('/')[-1].split('.')[0]

    cam = dao.shm(camShm)
    bg = dao.shm(f"/tmp/{baseName}Bg.im.shm")
    bgp = dao.shm(f"/tmp/{baseName}BgPercent.im.shm", np.zeros((1, 1)).astype(np.uint32))
    bk = bg.get_data()*0
    bg.set_data(bk)
    for k in range(nFrame):
        sys.stdout.write(f"\raveraging... {k+1}/{nFrame}")
        sys.stdout.flush()
        bk = bk+cam.get_data(check=True)
        bgp.set_data(bgp.get_data()*0+np.uint32(100*(k+1)/nFrame))
    print('\n')
    bk = bk/nFrame
    bg.set_data(bk)
    bgp.set_data(bgp.get_data()*0+np.uint32(100))
    return 0


if __name__ == '__main__':
    sys.exit(main())
