#!/usr/bin/env python3
"""
__NAME__ValidPix.py [-n N] [--threshold 0.3] [--modulate] [--pup [MARGIN]] [--show] [--reset]

Measure the illuminated pixels of the pyramid (Illum, __NAME__WfsIllumPix) and,
with --pup, the pixels of the signal (Pup, __NAME__WfsValidPix).

    default      Illum: mean of N frames of __NAME__WfsRaw minus __NAME__WfsBg; a
                 pixel is illuminated when above threshold x the maximum of its
                 quadrant (each of the 4 pupil images on its own), kept inside
                 Pup. Written to __NAME__WfsIllumPix at once (the running pipeline
                 takes it at the next frame, the signal keeps its size) and saved
                 to $DAODATA/calibration/__NAME__IllumPix.npy. Then set the
                 reference again (__NAME__Ref.py set) and calibrate.
    --pup [M]    also Pup = Illum widened by M pixels (default: wfs.pupilMargin, 2),
                 Illum measured on the whole frame; saved to __NAME__ValidPix.npy.
                 Pup sets the size of the signal and of the I2M: it takes effect
                 at the next __NAME__Start, then calibrate again
    --modulate   poke random DM commands meanwhile (daoToolsLib.select_valid_pixels),
                 so the pupil edges light up as they will in closed loop
    --show       print the numbers, change and save nothing
    --reset      delete both saved masks: the pupil discs of the configuration
                 (wfs.pupilDiameter, pupilSeparation, pupilMargin) again; Illum
                 at once, Pup at the next __NAME__Start

Before any measurement Pup is the 4 pupil discs of the configuration a little
widened, Illum the discs themselves (__NAME__Wfs.py).
"""
import argparse
import os

import dao
import numpy as np

import daoToolsLib as lib
from __NAME__Paths import load_config, save_npy, shm
from __NAME__Wfs import ILLUM_PIX_NPY, VALID_PIX_NPY, default_illum, pupil_discs, pupil_margin


def quadrant_threshold(frame, threshold):
    """Pixels above threshold x the maximum of their quadrant."""
    sy, sx = frame.shape
    mask = np.zeros(frame.shape, dtype=bool)
    for j in range(2):
        for k in range(2):
            ys, xs = slice(j * sy // 2, (j + 1) * sy // 2), slice(k * sx // 2, (k + 1) * sx // 2)
            q = frame[ys, xs]
            if q.max() > 0:
                mask[ys, xs] = q > threshold * q.max()
    return mask


def widen(mask, margin):
    """mask grown by a disc of radius margin (pixels)."""
    out = mask.copy()
    m = int(np.ceil(margin))
    sy, sx = mask.shape
    for dy in range(-m, m + 1):
        for dx in range(-m, m + 1):
            if dy * dy + dx * dx > margin * margin:
                continue
            out[max(dy, 0):sy + min(dy, 0), max(dx, 0):sx + min(dx, 0)] |= \
                mask[max(-dy, 0):sy + min(-dy, 0), max(-dx, 0):sx + min(-dx, 0)]
    return out


EXAMPLES = """examples:
  __NAME__ValidPix.py --show            the numbers only, nothing changed
  __NAME__ValidPix.py                   Illum measured, applied at once, saved
  __NAME__ValidPix.py --pup --modulate  Pup too (next __NAME__Start), DM poked meanwhile
  __NAME__ValidPix.py --reset           back to the configuration's pupil discs
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-n', '--nframes', type=int, default=100)
    ap.add_argument('--threshold', type=float, default=0.3,
                    help='fraction of the quadrant maximum')
    ap.add_argument('--modulate', action='store_true', help='random DM pokes meanwhile')
    ap.add_argument('--amp', type=float, default=0.3, help='poke amplitude with --modulate')
    ap.add_argument('--pup', nargs='?', type=float, const=-1.0, default=None, metavar='MARGIN',
                    help='also set Pup: Illum widened by MARGIN pixels (next start)')
    ap.add_argument('--show', action='store_true', help='change and save nothing')
    ap.add_argument('--reset', action='store_true', help='back to the pupil discs of the configuration')
    args = ap.parse_args()

    cfg = load_config()
    pupShm, illumShm = dao.shm(shm('WfsValidPix')), dao.shm(shm('WfsIllumPix'))
    pup = pupShm.get_data() > 0

    if args.reset:
        for path in (VALID_PIX_NPY, ILLUM_PIX_NPY):
            if os.path.exists(path):
                os.remove(path)
        illum = default_illum(cfg, pup)
        illumShm.set_data(illum.astype(np.uint32))
        discs = pupil_discs(cfg) is not None
        print(f'__NAME__: saved masks removed; Illum {int(illum.sum())} pixels now, Pup '
              f'{"the pupil discs" if discs else "the whole frame"} at the next __NAME__Start')
        return

    raw = dao.shm(shm('WfsRaw'))
    if args.modulate:
        lit = lib.select_valid_pixels(dao.shm(shm('DmCmd01')), raw, threshold=args.threshold,
                                      n_iter=args.nframes, amp=args.amp)
    else:
        frame = lib.average(raw, args.nframes, skip=0) - dao.shm(shm('WfsBg')).get_data()
        lit = quadrant_threshold(frame, args.threshold)
    if not lit.any():
        raise SystemExit('no pixel above the threshold: is the WFS lit (twin or camera running)?')

    if args.pup is not None:
        margin = args.pup if args.pup >= 0 else pupil_margin(cfg)
        newPup = widen(lit, margin)
        print(f'__NAME__: Illum {int(lit.sum())} pixels, Pup {int(newPup.sum())} '
              f'(Illum + {margin:g} px) of {lit.size}')
        if args.show:
            return
        print(f'saved {save_npy("IllumPix", lit.astype(np.uint8))}')
        print(f'saved {save_npy("ValidPix", newPup.astype(np.uint8))}')
        print('restart (__NAME__Start), then __NAME__Ref.py set and calibrate (__NAME__Calibrate.py)')
        return

    illum = lit & pup
    outside = int((lit & ~pup).sum())
    print(f'__NAME__: Illum {int(illum.sum())} pixels of Pup {int(pup.sum())}'
          + (f'; {outside} lit pixels outside Pup, ignored (--pup to widen Pup)' if outside else ''))
    if args.show:
        return
    illumShm.set_data(illum.astype(np.uint32))
    print(f'saved {save_npy("IllumPix", illum.astype(np.uint8))}: applied now; '
          'then __NAME__Ref.py set and calibrate (__NAME__Calibrate.py)')


if __name__ == '__main__':
    main()
