#!/usr/bin/env python3
"""
__NAME__ComputeCM.py [--svd 1e-3] [--nmodes N]

Re-invert the interaction matrix saved by __NAME__Calibrate.py
($DAODATA/calibration/__NAME__IM.npy) and write __NAME__I2M — lets you retune
the SVD cutoff or truncate the mode count without re-measuring.
"""
import argparse
import os

import numpy as np

from __NAME__Calibrate import write_cm

IM_NPY = os.path.join(os.getenv('DAODATA', os.getcwd()), 'calibration', '__NAME__IM.npy')


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--svd', type=float, default=1e-3, help='pinv cutoff')
    ap.add_argument('-n', '--nmodes', type=int, help='keep only the first N modes')
    args = ap.parse_args()

    imat = np.load(IM_NPY)
    if args.nmodes:
        imat = imat[:, :args.nmodes]
    i2m = write_cm(imat, args.svd)
    print(f'wrote __NAME__I2M {i2m.shape}  (svd={args.svd})')


if __name__ == '__main__':
    main()
