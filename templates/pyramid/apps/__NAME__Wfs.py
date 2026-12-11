"""
__NAME__Wfs.py -- what is pyramid in the __NAME__ pipeline: its SHMs and the
front of the real-time chain. The rest of __NAME__ is the same for every WFS.

    create_shms(cfg, create)  the WFS SHMs; returns the number of signal values
                              (the Pup pixels)
    front_stages(cfg)         [(role, stage)]: intensity normalisation
    pupil_discs(cfg, margin)  the 4 pupil images as discs (geometry of the config)

Two masks:

    Pup    __NAME__WfsValidPix: the pixels of the signal (its size, the I2M's).
           $DAODATA/calibration/__NAME__ValidPix.npy when saved
           (__NAME__ValidPix.py --pup), otherwise the 4 pupil discs of the
           configuration (wfs.pupilDiameter, pupilSeparation) widened by
           wfs.pupilMargin pixels: a little bigger than the pupils, so the
           illuminated pixels can move a bit without changing the signal size.
           Without wfs.pupilDiameter: the whole frame.
    Illum  __NAME__WfsIllumPix: the illuminated pixels, inside Pup. They
           normalise the flux and a Pup pixel outside them gives 0.
           $DAODATA/calibration/__NAME__IllumPix.npy when measured
           (__NAME__ValidPix.py, applied live), otherwise the pupil discs.

The intensity normalisation (daoCalIntensityNorm) subtracts the reference frame
(__NAME__WfsRef, __NAME__Ref.py set), normalised by its own illuminated flux,
from each normalised frame.
"""
import os

import numpy as np

from __NAME__Paths import calib, shm

TYPE = 'pyramid'
VALID_PIX_NPY = calib('ValidPix')        # Pup
ILLUM_PIX_NPY = calib('IllumPix')        # Illum


def pupil_discs(cfg, margin=0.0):
    """The 4 pupil images as discs, wfs.pupilDiameter / 2 + margin in radius, their
    centres wfs.pupilSeparation apart around the frame centre; None without
    wfs.pupilDiameter."""
    w = cfg['wfs']
    diameter = w.get('pupilDiameter')
    if not diameter:
        return None
    sizeY, sizeX = w['sizeY'], w['sizeX']
    half = (w.get('pupilSeparation') or diameter + 2) / 2
    y, x = np.mgrid[0:sizeY, 0:sizeX]
    cy, cx = (sizeY - 1) / 2, (sizeX - 1) / 2
    r2 = (diameter / 2 + margin) ** 2
    mask = np.zeros((sizeY, sizeX), dtype=bool)
    for dy in (-half, half):
        for dx in (-half, half):
            mask |= (y - cy - dy) ** 2 + (x - cx - dx) ** 2 <= r2
    return mask


def pupil_margin(cfg):
    margin = cfg['wfs'].get('pupilMargin')
    return 2 if margin is None else margin


def _saved(path, shape):
    if not os.path.exists(path):
        return None
    mask = np.load(path) > 0
    if mask.shape != shape:
        raise SystemExit(f'{path} is {mask.shape}, the frame is {shape}: '
                         'run __NAME__ValidPix.py again (or --reset)')
    return mask


def default_illum(cfg, pup):
    """Illum before any measurement: the pupil discs inside Pup (Pup without discs)."""
    discs = pupil_discs(cfg)
    return pup.copy() if discs is None else discs & pup


def create_shms(cfg, create):
    sizeY, sizeX = cfg['wfs']['sizeY'], cfg['wfs']['sizeX']       # rows, columns
    shape = (sizeY, sizeX)
    pup = _saved(VALID_PIX_NPY, shape)
    if pup is not None:
        origin = VALID_PIX_NPY
    else:
        margin = pupil_margin(cfg)
        pup = pupil_discs(cfg, margin)
        origin = f'the pupil discs + {margin} px' if pup is not None else 'the whole frame'
        if pup is None:
            pup = np.ones(shape, dtype=bool)
    illum = _saved(ILLUM_PIX_NPY, shape)
    illumOrigin = ILLUM_PIX_NPY
    if illum is None:
        illum, illumOrigin = default_illum(cfg, pup), 'the pupil discs'
    illum &= pup
    nSignal = int(pup.sum())
    print(f'__NAME__: Pup {nSignal} pixels, from {origin}; Illum {int(illum.sum())}, from {illumOrigin}')

    create('WfsRaw', np.zeros(shape, dtype=np.uint16))
    create('WfsFF', np.ones(shape, dtype=np.float32))
    create('WfsBg', np.zeros(shape, dtype=np.float32))
    create('WfsRef', np.zeros(shape, dtype=np.float32))
    create('WfsValidPix', pup.astype(np.uint32))
    create('WfsIllumPix', illum.astype(np.uint32))
    create('WfsSignal', np.zeros((nSignal, 1), dtype=np.float32), gpu=True)
    return nSignal


def front_stages(cfg):
    return [
        ('extract', {'calIntensityNorm': {
            'in': shm('WfsRaw'), 'ff': shm('WfsFF'), 'bg': shm('WfsBg'), 'ref': shm('WfsRef'),
            'validPix': shm('WfsValidPix'), 'illumPix': shm('WfsIllumPix'),
            'out': shm('WfsSignal')}}),
    ]
