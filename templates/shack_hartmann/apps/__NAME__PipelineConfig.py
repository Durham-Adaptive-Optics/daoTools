#!/usr/bin/env python3
"""
__NAME__PipelineConfig.py -- write the daoGpuPipeline / daoCpuPipeline configuration
of the __NAME__ real-time chain, and list its stages.

    __NAME__PipelineConfig.py --gpu  /tmp/__NAME__Pipeline.yaml
    __NAME__PipelineConfig.py --cpu  /tmp/__NAME__Pipeline.yaml

prints one line per stage: "<tmux session> <role> <stage index>". __NAME__Start uses
it to start the chain as one process (daoGpuPipeline -c / daoCpuPipeline -c), or one
process per stage (daoGpuPipeline -c <file> -s <index>) under the usual session
names.

The chain, the same SHMs as the separate processes:

    pyramid         calIntensityNorm -> mvm (I2M) -> leakyIntegrator -> mvm (M2A)
    Shack-Hartmann  pixelCalibrate -> centroidRelativeRef -> mvm (I2M)
                    -> leakyIntegrator -> mvm (M2A)

The leaky integrator works on the modes, so it keeps their mean (keepPiston).
daoCpuPipeline has no calIntensityNorm stage yet: in --cpu the pyramid's
intensity normalisation stays its own process (daoCalIntensityNorm) and the
pipeline starts at the I2M, triggered by __NAME__WfsSignal.

Run it after __NAME__CreateShm.py: the Shack-Hartmann sub-aperture count is read
from __NAME__WfsSubApCentre.
"""
import argparse
import os

import yaml

DAODATA = os.getenv('DAODATA', os.getcwd())
CONFIG_PATH = os.path.join(DAODATA, 'config', '__NAME__.yaml')


def shm(name):
    return f'/tmp/__NAME__{name}.im.shm'


def back_end(cfg):
    """mvm (I2M) -> leaky integrator on the modes -> mvm (M2A): (session, role, stage)."""
    first = 3 if cfg['wfs']['type'] == 'pyramid' else 4
    return [
        (f'__NAME___{first}_I2M', 'i2m',
         {'mvm': {'in': shm('WfsSignal'), 'matrix': shm('I2M'), 'out': shm('Modes')}}),
        (f'__NAME___{first + 1}_LOOP', 'loop',
         {'leakyIntegrator': {'in': shm('Modes'), 'out': shm('LoopCmd'),
                              'loop': shm('LoopEnable'), 'gain': shm('LoopGain'),
                              'leak': shm('LoopLeak'), 'enable': shm('IntegratorEnable'),
                              'offset': shm('LoopOffset'), 'keepPiston': True}}),
        (f'__NAME___{first + 2}_M2A', 'm2a',
         {'mvm': {'in': shm('LoopCmd'), 'matrix': shm('M2A'), 'out': shm('DmCmd00')}}),
    ]


def stages(cfg, cpu):
    if cfg['wfs']['type'] == 'pyramid':
        front = [] if cpu else [
            ('__NAME___2_EXTRACT', 'extract',
             {'calIntensityNorm': {'in': shm('WfsRaw'), 'ff': shm('WfsFF'), 'bg': shm('WfsBg'),
                                   'ref': shm('WfsRef'), 'validPix': shm('WfsValidPix'),
                                   'illumPix': shm('WfsIllumPix'), 'out': shm('WfsSignal')}}),
        ]
    else:
        import dao
        nbSuba = dao.shm(shm('WfsSubApCentre')).get_data().size // 2
        b = cfg['wfs']['subaSize']
        box = b if b % 2 else b - 1                       # as __NAME__CreateShm.py
        front = [
            ('__NAME___2_CALIB', 'extract',
             {'pixelCalibrate': {'in': shm('WfsRaw'), 'ff': shm('WfsFF'), 'bg': shm('WfsBg'),
                                 'out': shm('WfsImCal')}}),
            ('__NAME___3_CENTROID', 'centroid',
             {'centroidRelativeRef': {'in': shm('WfsImCal'), 'subApCentre': shm('WfsSubApCentre'),
                                      'ref': shm('WfsRef'), 'threshold': shm('WfsThreshold'),
                                      'out': shm('WfsSignal'), 'subaSize': box,
                                      'nbSuba': nbSuba, 'minFlux': shm('WfsMinFlux')}}),
        ]
    return front + back_end(cfg)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument('--gpu', action='store_true', help='for daoGpuPipeline (device 0)')
    mode.add_argument('--cpu', action='store_true', help='for daoCpuPipeline')
    ap.add_argument('output', help='YAML file to write')
    args = ap.parse_args()

    with open(CONFIG_PATH) as f:
        cfg = yaml.safe_load(f)
    st = stages(cfg, args.cpu)
    trigger = list(st[0][2].values())[0]['in']
    conf = {}
    if args.gpu:
        # the GPU chosen by __NAME__Start (CUDA_VISIBLE_DEVICES) is device 0
        conf['device'] = 0
    conf['trigger'] = {'shm': trigger}
    if args.cpu:
        conf['blasThreads'] = 1
    conf['stages'] = [s for _, _, s in st]
    with open(args.output, 'w') as f:
        f.write(f'# written by __NAME__PipelineConfig.py --{"gpu" if args.gpu else "cpu"}\n')
        yaml.safe_dump(conf, f, sort_keys=False, default_flow_style=None, width=100)
    for i, (session, role, _) in enumerate(st):
        print(session, role, i)


if __name__ == '__main__':
    main()
