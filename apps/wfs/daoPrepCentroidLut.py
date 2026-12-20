#!/usr/bin/env python3
"""Build the look-up table used by daoComputeCentroidsSlow.py: the square
image of the image SHM is split into nbSuba x nbSuba sub-apertures of
floor(size/nbSuba) pixels; row k of the LUT holds the flat pixel indexes of
sub-aperture k. The LUT SHM (uint32, nbSuba^2 x subaSize^2) is created.

examples:
  daoPrepCentroidLut.py -i /tmp/cam.im.shm -n 10 -l /tmp/lut.im.shm
  daoPrepCentroidLut.py --imShm /tmp/shwfs.im.shm --nbSuba 20 --lutShm /tmp/shLut.im.shm
"""

import argparse
import sys


def main(argv=None):
    """Parse the command line and create the LUT SHM."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-i", "--imShm", default="/tmp/image.im.sh",
                        help="image SHM giving the detector size (default: %(default)s)")
    parser.add_argument("-n", "--nbSuba", type=int, default=1,
                        help="number of sub-apertures across (default: %(default)s)")
    parser.add_argument("-l", "--lutShm", default="/tmp/lut.im.sh",
                        help="LUT SHM to create (default: %(default)s)")
    args = parser.parse_args(argv)

    import numpy as np
    import daoShm

    nbSuba = args.nbSuba
    imShm = daoShm.shm(args.imShm)

    detSize = imShm.get_data().shape[0]
    maxSubaSize = int(np.floor(detSize/nbSuba))

    lut = np.linspace(0, detSize**2-1, detSize**2).reshape((detSize, detSize))
    lutMat = np.zeros((nbSuba**2, maxSubaSize**2)).astype(np.uint32)

    k = 1
    for i in np.linspace(0, detSize-maxSubaSize, nbSuba).astype(np.int32):
        for j in np.linspace(0, detSize-maxSubaSize, nbSuba).astype(np.int32):
            lutMat[k-1, :] = lut[i:i+maxSubaSize, j:j+maxSubaSize].flatten().astype(np.uint32)
            k += 1

    daoShm.shm(args.lutShm, lutMat)
    return 0


if __name__ == '__main__':
    sys.exit(main())
