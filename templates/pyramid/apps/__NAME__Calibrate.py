#!/usr/bin/env python3
"""
__NAME__Calibrate.py -- measure the interaction matrix and write __NAME__I2M.

Pokes the columns of __NAME__M2A (the modal basis; the twin writes a KL basis
there) through the manual DM channel __NAME__DmCmd01, push then pull, records
__NAME__WfsSignal, and writes I2M = pinv(interaction matrix) into
/tmp/__NAME__I2M.im.shm. The interaction matrix and the modal basis it was
measured on are saved to $DAODATA/calibration/__NAME__IM.npy and __NAME__M2A.npy:
__NAME__ComputeCM.py inverts the matrix again (other SVD cut-off, fewer modes),
and __NAME__Start loads both (an interaction matrix only holds with its basis).

Only the signal values the I2M uses are kept: every valid pixel for a pyramid,
the x and y slopes (not the flux and weight rows) for a Shack-Hartmann.

Something must feed __NAME__WfsRaw (the twin, a camera). The loop is opened for
the measurement and left open.

    __NAME__Calibrate.py [--amp 0.1] [--navg 20] [--zonal] [--svd 1e-3]

__NAME__CalibrateCtrl.py calls calibrate() directly.
"""
import argparse
import os

import dao
import numpy as np

import daoToolsLib as lib

M2A = '/tmp/__NAME__M2A.im.shm'
DM_POKE = '/tmp/__NAME__DmCmd01.im.shm'
WFS_SIGNAL = '/tmp/__NAME__WfsSignal.im.shm'
I2M = '/tmp/__NAME__I2M.im.shm'
LOOP_ENABLE = '/tmp/__NAME__LoopEnable.im.shm'
IM_NPY = os.path.join(os.getenv('DAODATA', os.getcwd()), 'calibration', '__NAME__IM.npy')
M2A_NPY = os.path.join(os.getenv('DAODATA', os.getcwd()), 'calibration', '__NAME__M2A.npy')


def calibrate(amp=0.1, navg=20, pause=0.02, svd=1e-3, zonal=False, progress=None):
    """Measure the interaction matrix, write __NAME__I2M; returns a status line.

    ``progress(done, total)`` is called during the push/pull sweep.
    """
    poke = dao.shm(DM_POKE)
    signal = dao.shm(WFS_SIGNAL)
    i2mShm = dao.shm(I2M)
    nSignal = i2mShm.get_data().shape[1]

    dao.shm(LOOP_ENABLE).set_data(np.zeros((1, 1), dtype=np.uint32))   # loop open
    poke.set_data(np.zeros_like(poke.get_data()))

    m2a = np.asarray(dao.shm(M2A).get_data(), dtype=np.float32)
    if zonal:
        imat = lib.calibration_zonal(poke, signal, n_avg=navg, amp=amp, pause=pause,
                                     normalized=False, progress=progress)
    else:
        if not np.any(m2a):
            raise RuntimeError('__NAME__M2A is zero: start the twin (it writes a KL basis) '
                               'or run __NAME__TwinLoadM2A.py first')
        imat = lib.calibration_modal(m2a, poke, signal, n_avg=navg, amp=amp, pause=pause,
                                     normalized=False, boost_low_order=False,
                                     progress=progress)
    imat = imat[:nSignal]

    os.makedirs(os.path.dirname(IM_NPY), exist_ok=True)
    np.save(IM_NPY, imat)
    np.save(M2A_NPY, m2a)
    write_cm(imat, svd, i2mShm)
    return (f'wrote {I2M}, saved {IM_NPY} and the basis: interaction matrix {imat.shape}, '
            f'condition {np.linalg.cond(imat):.1f} (loop open)')


def write_cm(imat, svd, i2mShm=None):
    """pinv of the interaction matrix into __NAME__I2M (zero-padded to its shape)."""
    if i2mShm is None:
        i2mShm = dao.shm(I2M)
    i2m = np.linalg.pinv(np.asarray(imat), rcond=svd).astype(np.float32)
    want = i2mShm.get_data().shape
    if i2m.shape != want:
        out = np.zeros(want, dtype=np.float32)
        r, c = min(want[0], i2m.shape[0]), min(want[1], i2m.shape[1])
        out[:r, :c] = i2m[:r, :c]
        i2m = out
    i2mShm.set_data(i2m)
    return i2m


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--amp', type=float, default=0.1, help='poke amplitude')
    ap.add_argument('--navg', type=int, default=20, help='frames averaged per push and per pull')
    ap.add_argument('--pause', type=float, default=0.02, help='settling time after a poke [s]')
    ap.add_argument('--svd', type=float, default=1e-3, help='pinv cut-off (relative)')
    ap.add_argument('--zonal', action='store_true', help='poke the actuators, not the modes')
    args = ap.parse_args()
    print('__NAME__: calibrating...')
    print(calibrate(amp=args.amp, navg=args.navg, pause=args.pause,
                    svd=args.svd, zonal=args.zonal))


if __name__ == '__main__':
    main()
