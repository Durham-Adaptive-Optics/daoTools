#!/usr/bin/env python3
"""
__NAME__ValidPix.py [-n N] [--threshold 0.3] [--modulate] [--show] [--reset]

Measure the valid pixels of the pyramid (the pixels that make the WFS signal) and
save them to $DAODATA/calibration/__NAME__ValidPix.npy. The number of valid pixels
sets the size of the signal and of the I2M, so they take effect at the next
__NAME__Start (which recreates the SHMs), and the I2M must be measured again.

    default      mean of N frames of __NAME__WfsRaw minus __NAME__WfsBg; a pixel is
                 valid when above threshold x the maximum of its quadrant (each of
                 the 4 pupil images is normalised on its own)
    --modulate   also poke random DM commands meanwhile (daoToolsLib.select_valid_pixels),
                 so the pupil edges light up as they will in closed loop
    --show       print the mask, do not save it
    --reset      delete the saved mask: every pixel valid at the next start
"""
import argparse
import os

import dao
import numpy as np

import daoToolsLib as lib

RAW = '/tmp/__NAME__WfsRaw.im.shm'
BG = '/tmp/__NAME__WfsBg.im.shm'
DM_POKE = '/tmp/__NAME__DmCmd01.im.shm'
PATH = os.path.join(os.getenv('DAODATA', os.getcwd()), 'calibration', '__NAME__ValidPix.npy')


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-n', '--nframes', type=int, default=100)
    ap.add_argument('--threshold', type=float, default=0.3,
                    help='fraction of the quadrant maximum')
    ap.add_argument('--modulate', action='store_true', help='random DM pokes meanwhile')
    ap.add_argument('--amp', type=float, default=0.3, help='poke amplitude with --modulate')
    ap.add_argument('--show', action='store_true', help='do not save')
    ap.add_argument('--reset', action='store_true', help='delete the saved mask')
    args = ap.parse_args()

    if args.reset:
        if os.path.exists(PATH):
            os.remove(PATH)
        print(f'__NAME__: {PATH} removed: every pixel valid at the next __NAME__Start')
        return

    raw = dao.shm(RAW)
    if args.modulate:
        mask = lib.select_valid_pixels(dao.shm(DM_POKE), raw, threshold=args.threshold,
                                       n_iter=args.nframes, amp=args.amp)
    else:
        acc = np.zeros(raw.get_data().shape, dtype=np.float64)
        for _ in range(args.nframes):
            acc += raw.get_data(check=True)
        acc = acc / args.nframes - dao.shm(BG).get_data()
        sy, sx = acc.shape
        mask = np.zeros(acc.shape, dtype=bool)
        for j in range(2):
            for k in range(2):
                q = acc[j * sy // 2:(j + 1) * sy // 2, k * sx // 2:(k + 1) * sx // 2]
                if q.max() > 0:
                    mask[j * sy // 2:(j + 1) * sy // 2, k * sx // 2:(k + 1) * sx // 2] = \
                        q > args.threshold * q.max()
    n = int(mask.sum())
    print(f'__NAME__: {n} valid pixels of {mask.size}')
    if n == 0:
        raise SystemExit('no pixel above the threshold: is the WFS lit (twin or camera running)?')
    if args.show:
        return
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    np.save(PATH, mask.astype(np.uint8))
    print(f'saved {PATH}: restart (__NAME__Start), then calibrate again (__NAME__Calibrate.py)')


if __name__ == '__main__':
    main()
