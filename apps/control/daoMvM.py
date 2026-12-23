#!/usr/bin/env python3
"""Matrix-vector multiply between SHMs: waits for each new vector frame,
computes output = matrix @ vector[:ncols] and writes it to the output SHM.
The matrix is reloaded when its counter changes. Uses CuPy on the GPU with
-g when available (falls back to numpy). Runs with nice 10 until Ctrl-C.

examples:
  daoMvM.py -m /tmp/matrix.im.shm -v /tmp/vector.im.shm -o /tmp/output.im.shm
  daoMvM.py -m /tmp/cm.im.shm -v /tmp/slopes.im.shm -o /tmp/modes.im.shm -g
"""

import argparse
import sys
import time


def main(argv=None):
    """Parse the command line and run the MvM loop."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-m", "--mat", "--matrix", dest="mat",
                        default="/tmp/matrix.im.shm",
                        help="matrix SHM (default: %(default)s)")
    parser.add_argument("-v", "--vec", "--vector", dest="vec",
                        default="/tmp/vector.im.shm",
                        help="input vector SHM (default: %(default)s)")
    parser.add_argument("-o", "--out", "--output", dest="out",
                        default="/tmp/output.im.shm",
                        help="output vector SHM (default: %(default)s)")
    parser.add_argument("-g", "--gpu", action="store_true",
                        help="compute on the GPU with CuPy")
    args = parser.parse_args(argv)

    import os
    import numpy as np
    import dao
    os.nice(10)

    print('daoMVM.py')
    gpu = False
    cp = None
    if args.gpu:
        try:
            import cupy as cp
            print("CuPy is available and imported.")
            gpu = True
        except ImportError:
            print("Cupy not install, using numpy instead")

    mShm = dao.shm(args.mat)
    mCounter = mShm.get_counter()
    if gpu:
        # copy the matrix to the GPU
        m = cp.array(mShm.get_data())
    else:
        m = mShm.get_data()
    vShm = dao.shm(args.vec)
    oShm = dao.shm(args.out)

    nV = int(m.shape[1])
    while 1:
        v = vShm.get_data(check=True)
        v = v[:nV]
        if gpu:
            v = cp.array(v)
            t0 = time.time()
            oShm.set_data(cp.asnumpy(cp.matmul(m, v[:nV])))
        else:
            t0 = time.time()
            oShm.set_data(np.matmul(m, v))
        t1 = time.time()
        sys.stdout.write(f"\rCM({mCounter}) MvM in {(t1 - t0) * 1000:.3f} ms")
        sys.stdout.flush()
        # update cm if needed
        if mCounter != mShm.get_counter():
            mCounter = mShm.get_counter()
            if gpu:
                m = cp.array(mShm.get_data())
            else:
                m = mShm.get_data()
            print("\nMatrix updated")


if __name__ == '__main__':
    sys.exit(main())
