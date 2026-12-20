#!/usr/bin/env python3
"""
__NAME__ComputeCM.py [--svd 1e-3] [-n N] [--quiet]

Invert the interaction matrix saved by __NAME__Calibrate.py
($DAODATA/calibration/__NAME__IM.npy) again and write __NAME__I2M: another SVD
cut-off, or only the first N modes, without measuring again. The modal basis it
was measured on (__NAME__M2A.npy) goes back into __NAME__M2A first: the matrix only
holds with that basis. __NAME__Start runs it to load the last calibration.

Nothing saved, or saved for another geometry (other valid pixels or
sub-apertures): says so, leaves __NAME__I2M as it is, exit 0. --quiet: no message
when nothing is saved.
"""
import argparse

import dao

from __NAME__Calibrate import write_cm
from __NAME__Paths import load_npy, shm


EXAMPLES = """examples:
  __NAME__ComputeCM.py                  the saved interaction matrix inverted again
  __NAME__ComputeCM.py --svd 1e-2       another cut-off
  __NAME__ComputeCM.py -n 50            only the first 50 modes
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--svd', type=float, default=1e-3, help='pinv cut-off (relative)')
    ap.add_argument('-n', '--nmodes', type=int, help='keep only the first N modes')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()

    nSignal = dao.shm(shm('I2M')).get_data().shape[1]
    imat = load_npy('IM', quiet=args.quiet, what='interaction matrix (__NAME__Calibrate.py)')
    if imat is None:
        return
    if imat.shape[0] != nSignal:
        print(f'__NAME__: the saved interaction matrix has {imat.shape[0]} signal values, '
              f'the pipeline {nSignal} (other valid pixels or sub-apertures): calibrate again')
        return
    m2aShm = dao.shm(shm('M2A'))
    m2a = load_npy('M2A', m2aShm.get_data().shape, what='modal basis')
    if m2a is None:
        return
    m2aShm.set_data(m2a)
    if args.nmodes:
        imat = imat[:, :args.nmodes]
    i2m = write_cm(imat, args.svd)
    print(f'__NAME__: I2M {i2m.shape} from the saved interaction matrix (svd {args.svd}), '
          'its basis in __NAME__M2A')


if __name__ == '__main__':
    main()
