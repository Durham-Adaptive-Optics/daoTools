#!/usr/bin/env python3
"""
__NAME__ComputeCM.py [--svd 1e-3] [-n N] [--quiet]

Invert the interaction matrix saved by __NAME__Calibrate.py
($DAODATA/calibration/__NAME__IM.npy) again and write __NAME__I2M: another SVD
cut-off, or only the first N modes, without measuring again. The modal basis it
was measured on (__NAME__M2A.npy) goes back into __NAME__M2A first: the matrix only
holds with that basis. __NAME__Start runs it to load the last calibration.

Nothing saved, or saved for another number of signal values (other valid pixels
or sub-apertures): says so, leaves __NAME__I2M as it is, exit 0. --quiet: no
message when nothing is saved.
"""
import argparse
import os

import dao
import numpy as np

from __NAME__Calibrate import I2M, M2A, M2A_NPY, write_cm

IM_NPY = os.path.join(os.getenv('DAODATA', os.getcwd()), 'calibration', '__NAME__IM.npy')


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--svd', type=float, default=1e-3, help='pinv cut-off (relative)')
    ap.add_argument('-n', '--nmodes', type=int, help='keep only the first N modes')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()

    if not os.path.exists(IM_NPY):
        if not args.quiet:
            print(f'__NAME__: no interaction matrix saved ({IM_NPY}): run __NAME__Calibrate.py')
        return
    imat = np.load(IM_NPY)
    nSignal = dao.shm(I2M).get_data().shape[1]
    if imat.shape[0] != nSignal:
        print(f'__NAME__: {IM_NPY} has {imat.shape[0]} signal values, the pipeline {nSignal} '
              '(other valid pixels or sub-apertures): calibrate again')
        return
    m2aShm = dao.shm(M2A)
    if os.path.exists(M2A_NPY):
        m2a = np.load(M2A_NPY).astype(np.float32)
        if m2a.shape != m2aShm.get_data().shape:
            print(f'__NAME__: {M2A_NPY} is {m2a.shape}, __NAME__M2A {m2aShm.get_data().shape}: '
                  'calibrate again')
            return
        m2aShm.set_data(m2a)
    if args.nmodes:
        imat = imat[:, :args.nmodes]
    i2m = write_cm(imat, args.svd)
    print(f'__NAME__: I2M {i2m.shape} from {IM_NPY} (svd {args.svd}), its basis in __NAME__M2A')


if __name__ == '__main__':
    main()
