"""
__NAME__Wfs.py -- what is Shack-Hartmann in the __NAME__ pipeline: its SHMs and
the front of the real-time chain. The rest of __NAME__ is the same for every WFS.

    create_shms(cfg, create)  the WFS SHMs; returns the number of signal values the
                              I2M uses (the x and y slopes of the valid sub-apertures)
    front_stages(cfg)         [(role, stage)]: pixel calibration, centroider

Valid sub-apertures: $DAODATA/calibration/__NAME__ValidSuba.npy when it exists
(__NAME__ValidPix.py measures it), otherwise a circular pupil (wfs.obstruction,
wfs.lightRatio: valid when at least that fraction of it is inside the pupil).

The centroider (daoComputeCentroidRelativeRef) measures each spot from the
sub-aperture's geometric centre (3.5 for 8 pixels), so a centred spot gives slopes
(0, 0) at start, with a box of subaSize pixels when odd, subaSize - 1 when even (its
box is always odd) around it, so no box crosses the frame's edge. It subtracts the reference slopes
(__NAME__WfsRef, __NAME__Ref.py set), thresholds each spot relative to its maximum
(__NAME__WfsThreshold) and zeroes sub-apertures below __NAME__WfsMinFlux.
"""
import os

import numpy as np

from __NAME__Paths import calib, shm

TYPE = 'shack_hartmann'
VALID_SUBA_NPY = calib('ValidSuba')


def circular_pupil(nb, obstruction, light_ratio, oversample=16):
    """Sub-apertures (nb x nb) with at least light_ratio of their area in the pupil."""
    n = nb * oversample
    c = (np.arange(n) + 0.5) / n * 2 - 1                    # -1 .. 1 across the pupil
    r = np.hypot(*np.meshgrid(c, c, indexing='ij'))
    lit = (r <= 1) & (r >= obstruction)
    frac = lit.reshape(nb, oversample, nb, oversample).mean(axis=(1, 3))
    return (frac >= light_ratio).astype(np.uint32)


def box_size(cfg):
    """The centroid box: odd, at most subaSize."""
    b = cfg['wfs']['subaSize']
    return b if b % 2 else b - 1


def valid_subapertures(cfg):
    w = cfg['wfs']
    nb = w['nbSuba']
    if os.path.exists(VALID_SUBA_NPY):
        valid = (np.load(VALID_SUBA_NPY) > 0).astype(np.uint32)
        if valid.shape != (nb, nb):
            raise SystemExit(f'{VALID_SUBA_NPY} is {valid.shape}, the WFS has {nb}x{nb} '
                             'sub-apertures: run __NAME__ValidPix.py again')
        return valid, VALID_SUBA_NPY
    return (circular_pupil(nb, w.get('obstruction', 0.0), w.get('lightRatio', 0.5)),
            'a circular pupil (no __NAME__ValidSuba.npy yet)')


def create_shms(cfg, create):
    w = cfg['wfs']
    b = w['subaSize']
    size = w['nbSuba'] * b
    valid, origin = valid_subapertures(cfg)
    rows, cols = np.nonzero(valid)                           # row-major order
    nValid = rows.size
    box = box_size(cfg)
    half = box // 2
    # the sub-apertures' geometric centres (3.5 for 8 pixels): a spot centred in its
    # sub-aperture gives slopes (0, 0), no reference needed
    centreX = cols * b + (b - 1) / 2.0
    centreY = rows * b + (b - 1) / 2.0
    print(f'__NAME__: {nValid} valid sub-apertures of {w["nbSuba"]}x{w["nbSuba"]}, '
          f'from {origin}; centroid box {box} px')

    boxes = np.zeros((size, size), dtype=np.uint32)          # the boxes, for the GUIs
    for x, y in zip(centreX, centreY):
        # the centroider's box: round(centre) +- box // 2 (roundf: halves away from 0)
        xi, yi = int(np.floor(x + 0.5)), int(np.floor(y + 0.5))
        boxes[yi - half:yi + half + 1, xi - half:xi + half + 1] = 1

    create('WfsRaw', np.zeros((size, size), dtype=np.uint16))
    create('WfsFF', np.ones((size, size), dtype=np.float32))
    create('WfsBg', np.zeros((size, size), dtype=np.float32))
    create('WfsImCal', np.zeros((size, size), dtype=np.float32), gpu=True)
    create('WfsSubaMask', valid)
    create('WfsValidPix', boxes)
    create('WfsIllumPix', boxes.copy())
    create('WfsSubApCentre', np.concatenate([centreX, centreY]).astype(np.float32).reshape(-1, 1))
    # reference slopes, subtracted by the centroider: zero until __NAME__Ref.py set
    create('WfsRef', np.zeros((2 * nValid, 1), dtype=np.float32))
    create('WfsThreshold', np.full((1, 1), w.get('threshold', 0.1), dtype=np.float32))
    create('WfsMinFlux', np.full((1, 1), w.get('minFlux', 0.0), dtype=np.float32))
    # x of every valid sub-aperture, then y, then flux, then weight; the I2M uses
    # the first 2 * nValid values (the slopes)
    create('WfsSignal', np.zeros((4 * nValid, 1), dtype=np.float32), gpu=True)
    return 2 * nValid


def front_stages(cfg):
    import dao
    nbSuba = dao.shm(shm('WfsSubApCentre')).get_data().size // 2
    return [
        ('extract', {'pixelCalibrate': {'in': shm('WfsRaw'), 'ff': shm('WfsFF'),
                                        'bg': shm('WfsBg'), 'out': shm('WfsImCal')}}),
        ('centroid', {'centroidRelativeRef': {
            'in': shm('WfsImCal'), 'subApCentre': shm('WfsSubApCentre'), 'ref': shm('WfsRef'),
            'threshold': shm('WfsThreshold'), 'out': shm('WfsSignal'),
            'subaSize': box_size(cfg), 'nbSuba': nbSuba, 'minFlux': shm('WfsMinFlux')}}),
    ]
