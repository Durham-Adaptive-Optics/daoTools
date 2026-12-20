#!/usr/bin/env python3
"""Shack-Hartmann centroiding in Python (slow, for tests): for each new image
frame, pixels below the threshold (element [0, 0] of the threshold SHM) are
zeroed and the threshold is subtracted; the nbSuba x nbSuba grid of
subaSize-pixel sub-apertures starting at pixel (offset, offset) is
centroided and written to the centroid SHM (created, nbSuba^2 x 2).

examples:
  daoComputeCentroids.py -i /tmp/cam.im.shm -t /tmp/threshold.im.shm -n 10 -s 12 -o 4 -c /tmp/centroids.im.shm
  daoComputeCentroids.py --imShm /tmp/shwfs.im.shm --nbSuba 20 --subaSize 8 --offset 0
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
    parser.add_argument("-t", "--thresholdShm", default="/tmp/threshold.im.shm",
                        help="threshold SHM, value at [0, 0] (default: %(default)s)")
    parser.add_argument("-o", "--offset", type=int, default=10,
                        help="first pixel of the sub-aperture grid (default: %(default)s)")
    parser.add_argument("-s", "--subaSize", type=int, default=10,
                        help="sub-aperture size in pixels (default: %(default)s)")
    parser.add_argument("-n", "--nbSuba", type=int, default=1,
                        help="number of sub-apertures across (default: %(default)s)")
    parser.add_argument("-c", "--centroidShm", "--centroidShmName", dest="centroidShm",
                        default="/tmp/centroids.im.sh",
                        help="output centroid SHM, created (default: %(default)s)")
    args = parser.parse_args(argv)

    import numpy as np
    import daoShm
    import daoTools

    nbSuba = args.nbSuba
    offset = args.offset
    imSize = nbSuba * args.subaSize
    imShm = daoShm.shm(args.imShm)
    thresholdShm = daoShm.shm(args.thresholdShm)

    centroid = np.zeros((nbSuba**2, 2))
    # create centroid SHM
    centroidShm = daoShm.shm(args.centroidShm, centroid)

    # Create SH WFS
    shWfs = daoTools.ShackHartmannWFS(nbSuba, nbSuba, args.subaSize)

    t1 = time.time()
    while 1:
        im = imShm.get_data(check=True)
        im[im < thresholdShm.get_data()[0, 0]] = 0
        im = im-thresholdShm.get_data()[0, 0]
        t0 = t1
        centroid = shWfs.compute_centroids(im[offset:offset+imSize, offset:offset+imSize])
        t1 = time.time()
        sys.stdout.write("\rcomp Time = %.6f" % (t1-t0))
        sys.stdout.flush()
        centroidShm.set_data(centroid)


if __name__ == '__main__':
    sys.exit(main())
