#!/usr/bin/env python3
"""
__NAME__Calibrate.py -- measure the interaction matrix and write __NAME__I2M.

Pokes the columns of __NAME__M2A (the modal basis; the twin writes a KL basis
there) through the manual DM channel __NAME__DmCmd01, push then pull, records
__NAME__WfsSignal, and writes I2M = pinv(interaction matrix) into __NAME__I2M.
The interaction matrix and the modal basis it was measured on are saved to
$DAODATA/calibration/__NAME__IM.npy and __NAME__M2A.npy: __NAME__ComputeCM.py
inverts the matrix again (other SVD cut-off, fewer modes), and __NAME__Start
loads both (an interaction matrix only holds with its basis).

Only the signal values the I2M uses are kept: every valid pixel for a pyramid,
the x and y slopes (not the flux and weight rows) for a Shack-Hartmann.

After each poke the first --skip frames are dropped (the command's latency: the
frame in flight, then the one it shows in); --navg frames are then averaged.
Something must feed __NAME__WfsRaw (the twin, a camera). The loop is opened for
the measurement and left open.

    __NAME__Calibrate.py [--amp 0.1] [--navg 20] [--skip 2] [--svd 1e-3]

__NAME__CalibrateCtrl.py calls calibrate() directly.
"""
import argparse

import dao
import numpy as np

import daoToolsLib as lib
from __NAME__Paths import save_npy, shm


def calibrate(amp=0.1, navg=20, skip=lib.FRESH_SKIP, svd=1e-3, progress=None):
    """Measure the interaction matrix, write __NAME__I2M; returns a status line.

    ``progress(done, total)`` is called during the push/pull sweep.
    """
    poke = dao.shm(shm('DmCmd01'))
    i2mShm = dao.shm(shm('I2M'))
    nSignal = i2mShm.get_data().shape[1]
    m2a = np.asarray(dao.shm(shm('M2A')).get_data(), dtype=np.float32)
    if not np.any(m2a):
        raise RuntimeError('__NAME__M2A is zero: start the twin (it writes a KL basis) '
                           'or run __NAME__TwinLoadM2A.py first')

    dao.shm(shm('LoopEnable')).set_data(np.zeros((1, 1), dtype=np.uint32))   # loop open
    poke.set_data(np.zeros_like(poke.get_data()))
    imat = lib.calibration_modal(m2a, poke, dao.shm(shm('WfsSignal')), n_avg=navg, amp=amp,
                                 normalized=False, boost_low_order=False,
                                 progress=progress, skip=skip)[:nSignal]
    path = save_npy('IM', imat)
    save_npy('M2A', m2a)
    write_cm(imat, svd, i2mShm)
    return (f'wrote __NAME__I2M, saved {path} and the basis: interaction matrix {imat.shape}, '
            f'condition {np.linalg.cond(imat):.1f} (loop open)')


def write_cm(imat, svd, i2mShm=None):
    """pinv of the interaction matrix into __NAME__I2M (zero-padded to its shape)."""
    if i2mShm is None:
        i2mShm = dao.shm(shm('I2M'))
    i2m = np.linalg.pinv(np.asarray(imat), rcond=svd).astype(np.float32)
    want = i2mShm.get_data().shape
    if i2m.shape != want:
        out = np.zeros(want, dtype=np.float32)
        r, c = min(want[0], i2m.shape[0]), min(want[1], i2m.shape[1])
        out[:r, :c] = i2m[:r, :c]
        i2m = out
    i2mShm.set_data(i2m)
    return i2m


EXAMPLES = """examples:
  __NAME__Calibrate.py                         default poke 0.1, 20 frames per push / pull
  __NAME__Calibrate.py --amp 0.05 --navg 3     the twin: smaller pokes, fewer frames
  __NAME__Calibrate.py --svd 1e-2              a harder cut-off of the inversion
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--amp', type=float, default=0.1, help='poke amplitude')
    ap.add_argument('--navg', type=int, default=20, help='frames averaged per push and per pull')
    ap.add_argument('--skip', type=int, default=lib.FRESH_SKIP,
                    help='frames dropped after each poke (its latency)')
    ap.add_argument('--svd', type=float, default=1e-3, help='pinv cut-off (relative)')
    args = ap.parse_args()
    print('__NAME__: calibrating...')
    print(calibrate(amp=args.amp, navg=args.navg, skip=args.skip, svd=args.svd))


if __name__ == '__main__':
    main()
