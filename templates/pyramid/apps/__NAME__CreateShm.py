#!/usr/bin/env python3
"""
__NAME__CreateShm.py — create the shared-memory segments for the __NAME__
baseline pyramid WFS pipeline.

Run once after a reboot, or whenever the SHM segments have been deleted.
"""
import os

import dao
import numpy as np
import yaml

CONFIG_PATH = os.getenv('DAODATA', os.getcwd()) + '/config/__NAME__.yaml'

with open(CONFIG_PATH) as f:
    cfg = yaml.safe_load(f)

sizeX = cfg['wfs']['sizeX']
sizeY = cfg['wfs']['sizeY']
nSignal = cfg['wfs']['nSignal']
nModes = cfg['wfs']['nModes']
nAct = cfg['dm']['nActuators']
dmMap = np.array(cfg['dm']['map'], dtype=np.uint32)
sciPix = cfg['sci']['pixels']
gain = cfg['loop']['gain']
leak = cfg['loop']['leak']


def create(name, data):
    dao.shm(f'/tmp/{name}.im.shm', data, logLevel=0)
    print(f'created /tmp/{name}.im.shm  shape={data.shape}  dtype={data.dtype}')


# --- timing --------------------------------------------------------------
create('__NAME__Clock', np.zeros((1, 1), dtype=np.float32))
create('__NAME__ClockFreq', np.zeros((1, 1), dtype=np.float32))

# --- WFS: raw image + calibration/normalization inputs --------------------
create('__NAME__WfsRaw', np.zeros((sizeX, sizeY), dtype=np.uint16))
create('__NAME__WfsFF', np.ones((sizeX, sizeY), dtype=np.float32))
create('__NAME__WfsBg', np.zeros((sizeX, sizeY), dtype=np.float32))
create('__NAME__WfsRef', np.zeros((sizeX, sizeY), dtype=np.float32))

# Valid/illuminated pixel masks: the baseline marks the first nSignal pixels
# (in flattened order) as valid so the intensity SHM comes out to exactly
# nSignal elements. Replace with a real pupil/pyramid-quadrant mask before
# using this pipeline for anything but wiring tests.
validPix = np.zeros((sizeX, sizeY), dtype=np.uint32)
validPix.flat[:nSignal] = 1
create('__NAME__WfsValidPix', validPix)
create('__NAME__WfsIllumPix', validPix.copy())

create('__NAME__WfsSignal', np.zeros((nSignal, 1), dtype=np.float32))

# --- reconstruction matrices ---------------------------------------------
# I2M: zero placeholder — needs a real interaction matrix (calibration).
# M2A: zero here, but the twin fills it with a default KL modal basis on
#      startup (or run __NAME__TwinLoadM2A.py).
create('__NAME__I2M', np.zeros((nModes, nSignal), dtype=np.float32))
create('__NAME__Modes', np.zeros((nModes, 1), dtype=np.float32))
create('__NAME__M2A', np.zeros((nAct, nModes), dtype=np.float32))

# --- loop control ----------------------------------------------------------
create('__NAME__LoopOffset', np.zeros((nModes, 1), dtype=np.float32))
create('__NAME__LoopCmd', np.zeros((nModes, 1), dtype=np.float32))
create('__NAME__LoopEnable', np.zeros((1, 1), dtype=np.uint32))   # loop open by default
create('__NAME__LoopGain', np.full((1, 1), gain, dtype=np.float32))
create('__NAME__LoopLeak', np.full((1, 1), leak, dtype=np.float32))

# --- science camera ----------------------------------------------------
create('__NAME__SciImg', np.zeros((sciPix, sciPix), dtype=np.float32))
create('__NAME__SciBg', np.zeros((sciPix, sciPix), dtype=np.float32))

# --- camera-control interface (a real camera controller reads these; the
#     twin ignores them). __NAME__SetGain.py etc. write here. ---------
for cam in ('Wfs', 'Sci'):
    create(f'__NAME__{cam}CamFps', np.full((1, 1), 100.0, dtype=np.float32))
    create(f'__NAME__{cam}CamGain', np.ones((1, 1), dtype=np.float32))
    create(f'__NAME__{cam}CamPgaGain', np.zeros((1, 1), dtype=np.float32))
    create(f'__NAME__{cam}CamHcg', np.zeros((1, 1), dtype=np.uint32))
    create(f'__NAME__{cam}BgPercent', np.zeros((1, 1), dtype=np.uint32))

# --- DM -----------------------------------------------------------------
# __NAME__DmMap: 2-D actuator layout (1 = valid). GUIs use it to show the
# nAct-long command vector as a 2-D map.
create('__NAME__DmMap', dmMap)
# __NAME__DmCmd is the *combined* DM command (what the twin / a real DM
# controller reads). daoShmCombiner sums the channels below into it, so the
# closed loop, manual pokes, a static flat and a disturbance can coexist:
#   __NAME__DmCmd00  closed-loop command       (M2A stage output)
#   __NAME__DmCmd01  manual / GUI pokes        (__NAME__DmCtrl.py)
#   __NAME__DmCmd02  static flat / NCPA offset
#   __NAME__DmCmd03  disturbance / turbulence injection (open-loop test signal)
create('__NAME__DmCmd', np.zeros((nAct, 1), dtype=np.float32))
for ch in range(4):
    create(f'__NAME__DmCmd{ch:02d}', np.zeros((nAct, 1), dtype=np.float32))

print('__NAME__: all SHM segments created.')
