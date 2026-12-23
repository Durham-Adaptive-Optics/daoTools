#!/usr/bin/env python3
"""Centre-of-gravity centroiding driven by a look-up table (slow, for tests):
for each new image frame, the pixels of sub-aperture k are the indexes in row
k of the LUT SHM (see daoPrepCentroidLut.py); the 2 x nbSuba^2 centroids are
written to the centroid SHM (created).

examples:
  daoComputeCentroidsSlow.py -i /tmp/cam.im.shm -l /tmp/lut.im.shm -c /tmp/centroids.im.shm
  daoComputeCentroidsSlow.py --imShm /tmp/shwfs.im.shm --lutShm /tmp/shLut.im.shm
"""

import argparse
import sys
import time


def main(argv=None):
    """Parse the command line and run the centroiding loop."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-i", "--imShm", default="/tmp/image.im.sh",
                        help="input image SHM (default: %(default)s)")
    parser.add_argument("-l", "--lutShm", default="/tmp/lut.im.sh",
                        help="LUT SHM, nbSuba^2 x subaSize^2 pixel indexes (default: %(default)s)")
    parser.add_argument("-c", "--centroidShm", "--centroidShmName", dest="centroidShm",
                        default="/tmp/centroids.im.sh",
                        help="output centroid SHM, created (default: %(default)s)")
    args = parser.parse_args(argv)

    import numpy as np
    import daoShm
    import daoTools

    imShm = daoShm.shm(args.imShm)
    lutShm = daoShm.shm(args.lutShm)
    lut = lutShm.get_data()
    nbSuba = int(np.sqrt(lut.shape[0]))
    subaSize = int(np.sqrt(lut.shape[1]))
    centroid = np.zeros((2, nbSuba**2))
    # create centroid SHM
    centroidShm = daoShm.shm(args.centroidShm, centroid)
    t1 = time.time()
    while 1:
        imFlat = imShm.get_data(check=True).flatten()
        t0 = t1
        lut = lutShm.get_data()
        for k in range(nbSuba**2):
            centroid[0, k], centroid[1, k] = daoTools.cog(imFlat[lut[k, :]].reshape(subaSize, subaSize))
        t1 = time.time()
        sys.stdout.write("\rcomp Time = %.6f" % (t1-t0))
        sys.stdout.flush()
        centroidShm.set_data(centroid)


if __name__ == '__main__':
    sys.exit(main())
