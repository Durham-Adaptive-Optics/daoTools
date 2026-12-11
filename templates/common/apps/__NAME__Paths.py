"""
__NAME__Paths.py -- where the __NAME__ files are, for every __NAME__ script.

    shm('WfsRaw')        /tmp/__NAME__WfsRaw.im.shm
    calib('IM')          $DAODATA/calibration/__NAME__IM.npy
    CONFIG               $DAODATA/config/__NAME__.yaml
    load_config()        that file, parsed
    save_npy(name, a)    a -> calib(name)
    load_npy(name, shape, quiet)  calib(name) as float32, or None (nothing saved,
                         or another shape: says so)

$DAODATA defaults to ~/DAODATA, as for waf install and __NAME__Start.
"""
import os

import numpy as np

DAODATA = os.getenv('DAODATA') or os.path.expanduser('~/DAODATA')
CONFIG = os.path.join(DAODATA, 'config', '__NAME__.yaml')


def shm(name):
    return f'/tmp/__NAME__{name}.im.shm'


def calib(name):
    return os.path.join(DAODATA, 'calibration', f'__NAME__{name}.npy')


def load_config():
    import yaml
    with open(CONFIG) as f:
        return yaml.safe_load(f)


def save_npy(name, data):
    path = calib(name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    np.save(path, data)
    return path


def load_npy(name, shape=None, quiet=False, what='calibration'):
    """calib(name) as float32; None (and a message) when missing or of another shape."""
    path = calib(name)
    if not os.path.exists(path):
        if not quiet:
            print(f'__NAME__: no {what} saved ({path})')
        return None
    data = np.load(path).astype(np.float32)
    if shape is not None and data.shape != tuple(shape):
        print(f'__NAME__: {path} is {data.shape}, expected {tuple(shape)} '
              '(other geometry?): not loaded')
        return None
    return data
