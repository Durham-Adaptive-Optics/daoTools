#!/usr/bin/env python3
"""
__NAME__CreateShm.py -- create the shared memories of the __NAME__ pipeline.

    __NAME__CreateShm.py            every SHM on the host (the CPU modes)
    __NAME__CreateShm.py --gpu 0    the SHMs between real-time stages as GPU SHMs on
                                    CUDA device 0, with a host mirror (the GPU modes
                                    of __NAME__Start; run with CUDA_VISIBLE_DEVICES set
                                    to the chosen GPU, which is then device 0)

__NAME__Start runs it before starting the processes. Every existing __NAME__ SHM is
replaced (new files, new semaphores): processes holding the old ones must be
restarted, which __NAME__Start does.

Sizes come from $DAODATA/config/__NAME__.yaml. The WFS SHMs, and the number of
signal values the I2M uses, come from __NAME__Wfs.py.
"""
import argparse

import dao
import numpy as np

import __NAME__Wfs as wfs
from __NAME__Paths import load_config, shm

NB_DM_CHANNELS = 4


EXAMPLES = """examples:
  __NAME__CreateShm.py                  every SHM on the host
  CUDA_VISIBLE_DEVICES=0 __NAME__CreateShm.py --gpu 0   the real-time SHMs on the GPU
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--gpu', type=int, default=None,
                    help='create the stage-to-stage SHMs on this CUDA device')
    args = ap.parse_args()

    cfg = load_config()
    nModes = cfg['wfs']['nModes']
    nAct = cfg['dm']['nActuators']
    sciPix = cfg['sci']['pixels']

    def create(name, data, gpu=False):
        path = shm(name)
        if gpu and args.gpu is not None:
            dao.shm(path, data, gpu=args.gpu, mirror=True)
            where = f'GPU {args.gpu} + host mirror'
        else:
            dao.shm(path, data)
            where = 'host'
        print(f'  {path:44s} {str(data.shape):12s} {str(data.dtype):8s} {where}')

    def scalar(name, value, dtype=np.float32):
        create(name, np.full((1, 1), value, dtype=dtype))

    # --- WFS: frame, pixel calibration, signal -------------------------------
    nSignal = wfs.create_shms(cfg, create)

    # --- reconstruction ------------------------------------------------------
    # I2M: zero until __NAME__Calibrate.py measures it (or __NAME__ComputeCM.py
    # rebuilds it from the saved interaction matrix). M2A: zero here; the twin
    # writes a KL basis at start-up (__NAME__TwinLoadM2A.py does it alone).
    create('I2M', np.zeros((nModes, nSignal), dtype=np.float32))
    create('Modes', np.zeros((nModes, 1), dtype=np.float32), gpu=True)
    create('M2A', np.zeros((nAct, nModes), dtype=np.float32))

    # --- control law: leaky integrator on the modes ----------------------------
    # LoopEnable opens (0) and closes (1) the loop; IntegratorEnable (1) lets it
    # write its channel at all (0: zeroed once, then silent). LoopCmd is its state.
    create('LoopOffset', np.zeros((nModes, 1), dtype=np.float32))
    create('LoopCmd', np.zeros((nModes, 1), dtype=np.float32), gpu=True)
    scalar('LoopEnable', 0, np.uint32)
    scalar('IntegratorEnable', 1, np.uint32)
    scalar('LoopGain', cfg['loop']['gain'])
    scalar('LoopLeak', cfg['loop']['leak'])

    # --- DM ------------------------------------------------------------------
    # __NAME__DmCmd is what the DM (or the twin) applies, the sum of
    #   __NAME__DmCmd00  the loop (M2A output)
    #   __NAME__DmCmd01  manual pokes (__NAME__DmCtrl.py, __NAME__Calibrate.py)
    #   __NAME__DmCmd02  static flat / NCPA offset (__NAME__Flat.py)
    #   __NAME__DmCmd03  disturbance (__NAME__ModulateDM.py)
    create('DmMap', np.array(cfg['dm']['map'], dtype=np.uint32))
    create('DmCmd', np.zeros((nAct, 1), dtype=np.float32))
    for ch in range(NB_DM_CHANNELS):
        create(f'DmCmd{ch:02d}', np.zeros((nAct, 1), dtype=np.float32))

    # --- science camera --------------------------------------------------------
    create('SciImg', np.zeros((sciPix, sciPix), dtype=np.float32))
    create('SciBg', np.zeros((sciPix, sciPix), dtype=np.float32))

    # --- clock (the --random source) -------------------------------------------
    scalar('Clock', 0)
    scalar('ClockFreq', 0)

    # --- camera control: what a camera controller reads (the twin ignores them) --
    for cam in ('Wfs', 'Sci'):
        scalar(f'{cam}CamFps', 100.0)
        scalar(f'{cam}CamGain', 1.0)
        scalar(f'{cam}CamPgaGain', 0.0)
        scalar(f'{cam}CamHcg', 0, np.uint32)
        scalar(f'{cam}BgPercent', 0, np.uint32)

    print('__NAME__: shared memories created.')


if __name__ == '__main__':
    main()
