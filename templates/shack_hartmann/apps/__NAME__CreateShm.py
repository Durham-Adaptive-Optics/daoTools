#!/usr/bin/env python3
"""
__NAME__CreateShm.py -- create the shared memories of the __NAME__ Shack-Hartmann pipeline.

    __NAME__CreateShm.py            every SHM on the host (the CPU modes)
    __NAME__CreateShm.py --gpu 0    the SHMs between real-time stages as GPU SHMs on
                                    CUDA device 0, with a host mirror (the GPU modes
                                    of __NAME__Start; run with CUDA_VISIBLE_DEVICES set
                                    to the chosen GPU, which is then device 0)

__NAME__Start runs it before starting the processes. Every existing __NAME__ SHM is
replaced (new files, new semaphores): processes holding the old ones must be
restarted, which __NAME__Start does.

Geometry, from $DAODATA/config/__NAME__.yaml: wfs.nbSuba sub-apertures across,
wfs.subaSize pixels each, the frame nbSuba*subaSize pixels square. The valid
sub-apertures come from $DAODATA/calibration/__NAME__ValidSuba.npy when it exists
(written by __NAME__ValidPix.py from the measured flux), otherwise from a circular
pupil (wfs.obstruction, wfs.lightRatio: a sub-aperture is valid when at least that
fraction of it is inside the pupil).

The centroider (daoComputeCentroidRelativeRef) uses a box centred on each valid
sub-aperture: subaSize pixels when subaSize is odd, subaSize - 1 when it is even
(its box always has an odd size), so no box crosses the frame's edge.
"""
import argparse
import os

import dao
import numpy as np
import yaml

DAODATA = os.getenv('DAODATA', os.getcwd())
CONFIG_PATH = os.path.join(DAODATA, 'config', '__NAME__.yaml')
VALID_SUBA_NPY = os.path.join(DAODATA, 'calibration', '__NAME__ValidSuba.npy')
NB_DM_CHANNELS = 4


def circular_pupil(nb, obstruction, light_ratio, oversample=16):
    """Sub-apertures (nb x nb) with at least light_ratio of their area in the pupil."""
    n = nb * oversample
    c = (np.arange(n) + 0.5) / n * 2 - 1                    # -1 .. 1 across the pupil
    r = np.hypot(*np.meshgrid(c, c, indexing='ij'))
    lit = (r <= 1) & (r >= obstruction)
    frac = lit.reshape(nb, oversample, nb, oversample).mean(axis=(1, 3))
    return (frac >= light_ratio).astype(np.uint32)


def box_size(suba_size):
    """The centroid box: odd, at most subaSize."""
    return suba_size if suba_size % 2 else suba_size - 1


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--gpu', type=int, default=None,
                    help='create the stage-to-stage SHMs on this CUDA device')
    args = ap.parse_args()

    with open(CONFIG_PATH) as f:
        cfg = yaml.safe_load(f)
    w = cfg['wfs']
    nb, b = w['nbSuba'], w['subaSize']
    size = nb * b
    nModes = w['nModes']
    nAct = cfg['dm']['nActuators']
    dmMap = np.array(cfg['dm']['map'], dtype=np.uint32)
    sciPix = cfg['sci']['pixels']
    gain = cfg['loop']['gain']
    leak = cfg['loop']['leak']

    def create(name, data, gpu=False):
        path = f'/tmp/{name}.im.shm'
        if gpu and args.gpu is not None:
            dao.shm(path, data, gpu=args.gpu, mirror=True)
            where = f'GPU {args.gpu} + host mirror'
        else:
            dao.shm(path, data)
            where = 'host'
        print(f'  {path:44s} {str(data.shape):12s} {str(data.dtype):8s} {where}')

    # --- valid sub-apertures and their boxes -----------------------------------
    if os.path.exists(VALID_SUBA_NPY):
        valid = (np.load(VALID_SUBA_NPY) > 0).astype(np.uint32)
        if valid.shape != (nb, nb):
            raise SystemExit(f'{VALID_SUBA_NPY} is {valid.shape}, the WFS has {nb}x{nb} '
                             'sub-apertures: run __NAME__ValidPix.py again')
        origin = VALID_SUBA_NPY
    else:
        valid = circular_pupil(nb, w.get('obstruction', 0.0), w.get('lightRatio', 0.5))
        origin = 'a circular pupil (no __NAME__ValidSuba.npy yet)'
    rows, cols = np.nonzero(valid)                           # row-major order
    nValid = rows.size
    box = box_size(b)
    half = (box - 1) // 2
    centreX = cols * b + half                                # box [c - half, c + half]
    centreY = rows * b + half
    print(f'__NAME__: {nValid} valid sub-apertures of {nb}x{nb}, from {origin}; '
          f'centroid box {box} px')

    pixMask = np.zeros((size, size), dtype=np.uint32)        # the boxes, for the GUIs
    for x, y in zip(centreX, centreY):
        pixMask[y - half:y + half + 1, x - half:x + half + 1] = 1

    # --- WFS: frame, pixel calibration, centroids --------------------------------
    create('__NAME__WfsRaw', np.zeros((size, size), dtype=np.uint16))
    create('__NAME__WfsFF', np.ones((size, size), dtype=np.float32))
    create('__NAME__WfsBg', np.zeros((size, size), dtype=np.float32))
    create('__NAME__WfsImCal', np.zeros((size, size), dtype=np.float32), gpu=True)
    create('__NAME__WfsSubaMask', valid)
    create('__NAME__WfsValidPix', pixMask)
    create('__NAME__WfsIllumPix', pixMask.copy())
    create('__NAME__WfsSubApCentre',
           np.concatenate([centreX, centreY]).astype(np.float32).reshape(-1, 1))
    # reference slopes, subtracted by the centroider: zero until __NAME__Ref.py set
    create('__NAME__WfsRef', np.zeros((2 * nValid, 1), dtype=np.float32))
    # threshold relative to each spot's maximum; minimum flux per sub-aperture
    create('__NAME__WfsThreshold', np.full((1, 1), w.get('threshold', 0.1), dtype=np.float32))
    create('__NAME__WfsMinFlux', np.full((1, 1), w.get('minFlux', 0.0), dtype=np.float32))
    # x of every valid sub-aperture, then y, then flux, then weight. The
    # reconstruction uses the first 2 * nValid values (the slopes).
    create('__NAME__WfsSignal', np.zeros((4 * nValid, 1), dtype=np.float32), gpu=True)

    # --- reconstruction ------------------------------------------------------
    # I2M: zero until __NAME__Calibrate.py measures it. M2A: zero here; the twin
    # writes a KL basis at start-up (__NAME__TwinLoadM2A.py does it alone).
    create('__NAME__I2M', np.zeros((nModes, 2 * nValid), dtype=np.float32))
    create('__NAME__Modes', np.zeros((nModes, 1), dtype=np.float32), gpu=True)
    create('__NAME__M2A', np.zeros((nAct, nModes), dtype=np.float32))

    # --- control law: leaky integrator on the modes ----------------------------
    # LoopEnable opens (0) and closes (1) the loop; IntegratorEnable (1) lets it
    # write its channel at all (0: zeroed once, then silent). LoopCmd is its state.
    create('__NAME__LoopOffset', np.zeros((nModes, 1), dtype=np.float32))
    create('__NAME__LoopCmd', np.zeros((nModes, 1), dtype=np.float32), gpu=True)
    create('__NAME__LoopEnable', np.zeros((1, 1), dtype=np.uint32))
    create('__NAME__IntegratorEnable', np.ones((1, 1), dtype=np.uint32))
    create('__NAME__LoopGain', np.full((1, 1), gain, dtype=np.float32))
    create('__NAME__LoopLeak', np.full((1, 1), leak, dtype=np.float32))

    # --- DM ------------------------------------------------------------------
    # __NAME__DmCmd is what the DM (or the twin) applies: daoShmCombiner sums
    #   __NAME__DmCmd00  the loop (M2A output)
    #   __NAME__DmCmd01  manual pokes (__NAME__DmCtrl.py, __NAME__Calibrate.py)
    #   __NAME__DmCmd02  static flat / NCPA offset (__NAME__Flat.py)
    #   __NAME__DmCmd03  disturbance (__NAME__ModulateDM.py)
    create('__NAME__DmMap', dmMap)
    create('__NAME__DmCmd', np.zeros((nAct, 1), dtype=np.float32))
    for ch in range(NB_DM_CHANNELS):
        create(f'__NAME__DmCmd{ch:02d}', np.zeros((nAct, 1), dtype=np.float32))

    # --- science camera --------------------------------------------------------
    create('__NAME__SciImg', np.zeros((sciPix, sciPix), dtype=np.float32))
    create('__NAME__SciBg', np.zeros((sciPix, sciPix), dtype=np.float32))

    # --- clock (the --random source) -------------------------------------------
    create('__NAME__Clock', np.zeros((1, 1), dtype=np.float32))
    create('__NAME__ClockFreq', np.zeros((1, 1), dtype=np.float32))

    # --- camera control: what a camera controller reads (the twin ignores them) --
    for cam in ('Wfs', 'Sci'):
        create(f'__NAME__{cam}CamFps', np.full((1, 1), 100.0, dtype=np.float32))
        create(f'__NAME__{cam}CamGain', np.ones((1, 1), dtype=np.float32))
        create(f'__NAME__{cam}CamPgaGain', np.zeros((1, 1), dtype=np.float32))
        create(f'__NAME__{cam}CamHcg', np.zeros((1, 1), dtype=np.uint32))
        create(f'__NAME__{cam}BgPercent', np.zeros((1, 1), dtype=np.uint32))

    print('__NAME__: shared memories created.')


if __name__ == '__main__':
    main()
