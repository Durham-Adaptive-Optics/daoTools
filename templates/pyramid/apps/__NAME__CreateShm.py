#!/usr/bin/env python3
"""
__NAME__CreateShm.py -- create the shared memories of the __NAME__ pyramid pipeline.

    __NAME__CreateShm.py            every SHM on the host (the CPU modes)
    __NAME__CreateShm.py --gpu 0    the SHMs between real-time stages as GPU SHMs on
                                    CUDA device 0, with a host mirror (the GPU modes
                                    of __NAME__Start; run with CUDA_VISIBLE_DEVICES set
                                    to the chosen GPU, which is then device 0)

__NAME__Start runs it before starting the processes. Every existing __NAME__ SHM is
replaced (new files, new semaphores): processes holding the old ones must be
restarted, which __NAME__Start does.

Sizes come from $DAODATA/config/__NAME__.yaml. The valid pixels (the pixels that
make the WFS signal) come from $DAODATA/calibration/__NAME__ValidPix.npy when it
exists (written by __NAME__ValidPix.py), otherwise every pixel of the frame is
valid. The signal, I2M and the reconstruction follow that count.
"""
import argparse
import os

import dao
import numpy as np
import yaml

DAODATA = os.getenv('DAODATA', os.getcwd())
CONFIG_PATH = os.path.join(DAODATA, 'config', '__NAME__.yaml')
VALID_PIX_NPY = os.path.join(DAODATA, 'calibration', '__NAME__ValidPix.npy')
NB_DM_CHANNELS = 4


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--gpu', type=int, default=None,
                    help='create the stage-to-stage SHMs on this CUDA device')
    args = ap.parse_args()

    with open(CONFIG_PATH) as f:
        cfg = yaml.safe_load(f)
    sizeY = cfg['wfs']['sizeY']           # rows
    sizeX = cfg['wfs']['sizeX']           # columns
    nModes = cfg['wfs']['nModes']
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

    # --- valid pixels ------------------------------------------------------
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

    # --- WFS: frame, calibration, signal -----------------------------------
    create('__NAME__WfsRaw', np.zeros((sizeY, sizeX), dtype=np.uint16))
    create('__NAME__WfsFF', np.ones((sizeY, sizeX), dtype=np.float32))
    create('__NAME__WfsBg', np.zeros((sizeY, sizeX), dtype=np.float32))
    create('__NAME__WfsRef', np.zeros((sizeY, sizeX), dtype=np.float32))
    create('__NAME__WfsValidPix', validPix)
    create('__NAME__WfsIllumPix', validPix.copy())
    create('__NAME__WfsSignal', np.zeros((nSignal, 1), dtype=np.float32), gpu=True)

    # --- reconstruction ------------------------------------------------------
    # I2M: zero until __NAME__Calibrate.py measures it (or __NAME__ComputeCM.py
    # rebuilds it from the saved interaction matrix). M2A: zero here; the twin
    # writes a KL basis at start-up (__NAME__TwinLoadM2A.py does it alone).
    create('__NAME__I2M', np.zeros((nModes, nSignal), dtype=np.float32))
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
