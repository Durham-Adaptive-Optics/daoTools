"""
__NAME__Wfs.py -- what is pyramid in the __NAME__ pipeline: its SHMs and the
front of the real-time chain. The rest of __NAME__ is the same for every WFS.

    create_shms(cfg, create)  the WFS SHMs; returns the number of signal values
                              (the valid pixels)
    front_stages(cfg)         [(role, stage)]: intensity normalisation

Valid pixels (the pixels that make the signal): $DAODATA/calibration/
__NAME__ValidPix.npy when it exists (__NAME__ValidPix.py measures it), otherwise
every pixel of the frame. The intensity normalisation (daoCalIntensityNorm)
subtracts the reference frame (__NAME__WfsRef, __NAME__Ref.py set), normalised by
its own illuminated flux, from each normalised frame.
"""
import os

import numpy as np

from __NAME__Paths import calib, shm

TYPE = 'pyramid'
VALID_PIX_NPY = calib('ValidPix')


def create_shms(cfg, create):
    sizeY, sizeX = cfg['wfs']['sizeY'], cfg['wfs']['sizeX']       # rows, columns
    if os.path.exists(VALID_PIX_NPY):
        validPix = (np.load(VALID_PIX_NPY) > 0).astype(np.uint32)
        if validPix.shape != (sizeY, sizeX):
            raise SystemExit(f'{VALID_PIX_NPY} is {validPix.shape}, the frame is '
                             f'{(sizeY, sizeX)}: run __NAME__ValidPix.py again')
        origin = VALID_PIX_NPY
    else:
        validPix = np.ones((sizeY, sizeX), dtype=np.uint32)
        origin = 'the whole frame (no __NAME__ValidPix.npy yet)'
    nSignal = int(validPix.sum())
    print(f'__NAME__: {nSignal} valid pixels, from {origin}')

    create('WfsRaw', np.zeros((sizeY, sizeX), dtype=np.uint16))
    create('WfsFF', np.ones((sizeY, sizeX), dtype=np.float32))
    create('WfsBg', np.zeros((sizeY, sizeX), dtype=np.float32))
    create('WfsRef', np.zeros((sizeY, sizeX), dtype=np.float32))
    create('WfsValidPix', validPix)
    create('WfsIllumPix', validPix.copy())
    create('WfsSignal', np.zeros((nSignal, 1), dtype=np.float32), gpu=True)
    return nSignal


def front_stages(cfg):
    return [
        ('extract', {'calIntensityNorm': {
            'in': shm('WfsRaw'), 'ff': shm('WfsFF'), 'bg': shm('WfsBg'), 'ref': shm('WfsRef'),
            'validPix': shm('WfsValidPix'), 'illumPix': shm('WfsIllumPix'),
            'out': shm('WfsSignal')}}),
    ]
