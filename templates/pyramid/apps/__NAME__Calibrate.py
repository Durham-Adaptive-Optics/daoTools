#!/usr/bin/env python3
"""
__NAME__Calibrate.py — measure the interaction matrix and write __NAME__I2M.

Pokes the columns of __NAME__M2A (the modal basis the twin loads) through the
manual DM channel __NAME__DmCmd01, records __NAME__WfsSignal push/pull, and
writes I2M = pinv(interaction matrix) into /tmp/__NAME__I2M.im.shm.

The pipeline must be running with something feeding __NAME__WfsRaw (start it
with the twin, or `-sim` + __NAME__TwinStart). The loop is forced open during
the measurement and left open afterwards.

    __NAME__Calibrate.py [--amp 0.1] [--navg 20] [--zonal] [--svd 1e-3]

The GUI __NAME__CalibrateCtrl.py drives the calibrate() function below directly
(no subprocess / terminal).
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


def calibrate(amp=0.1, navg=20, pause=0.02, svd=1e-3, zonal=False, progress=None):
    """Measure the IM and write __NAME__I2M. Returns a one-line status string.

    ``progress(done, total)`` is called during the push/pull sweep.
    """
    poke = dao.shm(DM_POKE)
    signal = dao.shm(WFS_SIGNAL)
    i2mShm = dao.shm(I2M)

    dao.shm(LOOP_ENABLE).set_data(np.zeros((1, 1), dtype=np.uint32))   # loop open
    poke.set_data(poke.get_data() * 0)

    if zonal:
        imat = lib.calibration_zonal(poke, signal, n_avg=navg, amp=amp, pause=pause,
                                     progress=progress)
    else:
        m2a = np.asarray(dao.shm(M2A).get_data(), dtype=np.float32)
        imat = lib.calibration_modal(m2a, poke, signal, n_avg=navg, amp=amp, pause=pause,
                                     normalized=False, boost_low_order=False,
                                     progress=progress)

    os.makedirs(os.path.dirname(IM_NPY), exist_ok=True)
    np.save(IM_NPY, imat)                                             # for __NAME__ComputeCM.py
    write_cm(imat, svd, i2mShm)
    return (f'wrote {I2M} + {IM_NPY}  imat{imat.shape}  '
            f'cond={np.linalg.cond(imat):.1f}  (loop is open)')


def write_cm(imat, svd, i2mShm=None):
    """pinv the interaction matrix and store it in __NAME__I2M (shape-fitted)."""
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
    ap.add_argument('--navg', type=int, default=20, help='frames averaged per push/pull')
    ap.add_argument('--pause', type=float, default=0.02, help='settle time [s]')
    ap.add_argument('--svd', type=float, default=1e-3, help='pinv cutoff')
    ap.add_argument('--zonal', action='store_true', help='poke actuators instead of modes')
    args = ap.parse_args()
    print('calibrating...')
    print(calibrate(amp=args.amp, navg=args.navg, pause=args.pause,
                    svd=args.svd, zonal=args.zonal))


if __name__ == '__main__':
    main()
