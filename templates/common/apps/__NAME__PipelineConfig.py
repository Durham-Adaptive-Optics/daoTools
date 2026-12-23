#!/usr/bin/env python3
"""
__NAME__PipelineConfig.py -- the __NAME__ real-time chain: the one place it is
described. __NAME__Start runs it to know what to start.

    __NAME__PipelineConfig.py MODE [--i2m-device D] [--m2a-device D]
                              [--spin] [--workers L] [-o FILE]

prints one line per process to start, tab-separated:

    <tmux session>  <role>  <pin>  <command>

<role> chooses the process's CPU (__NAME__Start pins it), <pin> is "rt" (the
whole process on that CPU) or "gpu" (only its loop thread, daoGpuPipeline -C).

MODE:
    separate   one process per stage (daoPixelCalibrate, daoMvM...); the MVMs on
               --i2m-device / --m2a-device: cpu (daoMvM, one BLAS thread) or
               gpu:N (daoMvMGPU on GPU N, nvidia-smi index)
    cpu        the chain in one daoCpuPipeline process (--spin: -W, --workers: -w)
    gpu        the chain in one daoGpuPipeline process: one CUDA graph per frame
    gpu-shm    the same GPU stages, one daoGpuPipeline process per stage (-s)

The pipeline modes write their configuration to FILE (default
/tmp/__NAME__Pipeline.yaml). A stage the pipeline program does not have runs as
its own process, before or after it.

The chain: the WFS front (__NAME__Wfs.py) -> mvm (I2M) -> leaky integrator on the
modes (keeps their mean: keepPiston, -P) -> mvm (M2A) -> DM channel combiner.
Run it after __NAME__CreateShm.py (a Shack-Hartmann reads its geometry from the SHMs).
"""
import argparse
import re
import subprocess
import sys

import yaml

import __NAME__Wfs as wfs
from __NAME__Paths import load_config, shm

NB_DM_CHANNELS = 4
PIPELINE_FILE = '/tmp/__NAME__Pipeline.yaml'

# the stages each pipeline program runs; the others run as their own process.
# daoGpuPipeline's combine is a host step after the frame: not with -s (gpu-shm).
FRONT = {'pixelCalibrate', 'centroidRelativeRef', 'calIntensityNorm', 'mvm', 'leakyIntegrator'}
NATIVE = {'cpu': FRONT | {'combine'}, 'gpu': FRONT | {'combine'}, 'gpu-shm': FRONT}


def stages(cfg):
    """[(role, stage)] of the whole chain, in order."""
    return wfs.front_stages(cfg) + [
        ('i2m', {'mvm': {'in': shm('WfsSignal'), 'matrix': shm('I2M'), 'out': shm('Modes')}}),
        ('loop', {'leakyIntegrator': {
            'in': shm('Modes'), 'out': shm('LoopCmd'), 'loop': shm('LoopEnable'),
            'gain': shm('LoopGain'), 'leak': shm('LoopLeak'), 'enable': shm('IntegratorEnable'),
            'offset': shm('LoopOffset'), 'keepPiston': True}}),
        ('m2a', {'mvm': {'in': shm('LoopCmd'), 'matrix': shm('M2A'), 'out': shm('DmCmd00')}}),
        ('combiner', {'combine': {'out': shm('DmCmd'),
                                  'channels': [shm(f'DmCmd{c:02d}') for c in range(NB_DM_CHANNELS)]}}),
    ]


def gpu_uuid(index):
    """The UUID of GPU <index> (nvidia-smi order): CUDA_VISIBLE_DEVICES with a plain
    index follows CUDA's own order, which need not be nvidia-smi's."""
    out = subprocess.run(['nvidia-smi', '--query-gpu=index,uuid', '--format=csv,noheader'],
                         capture_output=True, text=True).stdout
    for line in out.splitlines():
        i, _, uuid = line.partition(', ')
        if i.strip() == str(index) and re.match(r'^GPU-[0-9a-fA-F-]+$', uuid.strip()):
            return uuid.strip()
    sys.exit(f'__NAME__PipelineConfig: GPU {index} not found (nvidia-smi -L)')


def mvm_program(device):
    """cpu: daoMvM with one BLAS thread (OpenBLAS's default spins a thread per core,
    which stalls the loop for tens of ms when another process needs the core).
    gpu:N: daoMvMGPU, seeing GPU N only."""
    if device == 'cpu':
        return 'daoMvM -N 1'
    m = re.match(r'^gpu:(\d+)$', device)
    if not m:
        sys.exit(f"__NAME__PipelineConfig: invalid device '{device}' (cpu or gpu:N)")
    return f'CUDA_VISIBLE_DEVICES={gpu_uuid(m.group(1))} daoMvMGPU'


def process(kind, p, devices):
    """The standalone program of a stage."""
    if kind == 'pixelCalibrate':
        return f"daoPixelCalibrate -S {p['in']} {p['ff']} {p['bg']} {p['out']} -L"
    if kind == 'centroidRelativeRef':
        return (f"daoComputeCentroidRelativeRef -S {p['in']} {p['out']} {p['subApCentre']} "
                f"{p['ref']} {p['threshold']} {p['subaSize']} {p['nbSuba']} -f {p['minFlux']} -L")
    if kind == 'calIntensityNorm':
        return (f"daoCalIntensityNorm -S {p['in']} {p['ff']} {p['bg']} {p['ref']} "
                f"{p['validPix']} {p['illumPix']} {p['out']} -L")
    if kind == 'mvm':
        return f"{mvm_program(devices[p['matrix']])} -S {p['in']} {p['matrix']} {p['out']} -L"
    if kind == 'leakyIntegrator':
        return (f"daoLeakyIntegrator -S {p['in']} {p['offset']} {p['out']} {p['loop']} "
                f"{p['gain']} {p['leak']} -e {p['enable']}{' -P' if p['keepPiston'] else ''} -L")
    if kind == 'combine':
        return f"daoShmCombiner -S {p['out']} {len(p['channels'])} -L"
    raise ValueError(kind)


def split(chain, native):
    """chain -> (before, pipeline, after): the stages the pipeline program runs must
    follow each other; the others run as their own process around it."""
    inside = [i for i, (_, st) in enumerate(chain) if next(iter(st)) in native]
    if not inside:
        return chain, [], []
    first, last = inside[0], inside[-1]
    if len(inside) != last - first + 1:
        sys.exit('__NAME__PipelineConfig: a stage in the middle of the chain is not a '
                 'pipeline stage')
    return chain[:first], chain[first:last + 1], chain[last + 1:]


EXAMPLES = """examples:
  __NAME__PipelineConfig.py cpu                       one daoCpuPipeline process
  __NAME__PipelineConfig.py cpu --spin --workers 12,13
  __NAME__PipelineConfig.py separate --i2m-device gpu:0
  __NAME__PipelineConfig.py gpu --gpu 0 -o /tmp/__NAME__Pipeline.yaml
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('mode', choices=('separate', 'cpu', 'gpu', 'gpu-shm'))
    ap.add_argument('--i2m-device', default='cpu')
    ap.add_argument('--m2a-device', default='cpu')
    ap.add_argument('--gpu', default='0', help='GPU index (nvidia-smi) of the gpu modes')
    ap.add_argument('--spin', action='store_true', help='cpu: poll the trigger (-W)')
    ap.add_argument('--workers', help='cpu: worker CPU list (-w)')
    ap.add_argument('-o', '--output', default=PIPELINE_FILE)
    args = ap.parse_args()

    cfg = load_config()
    chain = stages(cfg)
    devices = {shm('I2M'): args.i2m_device, shm('M2A'): args.m2a_device}
    lines = []                                       # (session, role, pin, command)

    def standalone(part, first_index):
        for k, (role, st) in enumerate(part):
            kind, p = next(iter(st.items()))
            lines.append((f'__NAME___{first_index + k}_{role.upper()}', role, 'rt',
                          process(kind, p, devices)))

    if args.mode == 'separate':
        standalone(chain, 2)
    else:
        native = NATIVE[args.mode]
        before, inside, after = split(chain, native)
        standalone(before, 2)
        conf = {}
        if args.mode != 'cpu':
            conf['device'] = 0          # the GPU, seen alone through CUDA_VISIBLE_DEVICES
        conf['trigger'] = {'shm': next(iter(inside[0][1].values()))['in']}
        if args.mode == 'cpu':
            conf['blasThreads'] = 1
        conf['stages'] = [st for _, st in inside]
        with open(args.output, 'w') as f:
            f.write(f'# written by __NAME__PipelineConfig.py {args.mode}\n')
            yaml.safe_dump(conf, f, sort_keys=False, default_flow_style=None, width=100)

        if args.mode == 'cpu':
            opts = (' -W' if args.spin else '') + (f' -w {args.workers}' if args.workers else '')
            lines.append(('__NAME___PIPELINE', inside[0][0], 'rt',
                          f'daoCpuPipeline -c {args.output}{opts} -L'))
        else:
            env = f'CUDA_VISIBLE_DEVICES={gpu_uuid(args.gpu)}'
            if args.mode == 'gpu':
                lines.append(('__NAME___PIPELINE', inside[0][0], 'gpu',
                              f'{env} daoGpuPipeline -c {args.output} -L'))
            else:
                for k, (role, _) in enumerate(inside):
                    lines.append((f'__NAME___{2 + len(before) + k}_{role.upper()}', role, 'gpu',
                                  f'{env} daoGpuPipeline -c {args.output} -s {k} -L'))
        standalone(after, 2 + len(before) + len(inside))

    for line in lines:
        print('\t'.join(line))


if __name__ == '__main__':
    main()
