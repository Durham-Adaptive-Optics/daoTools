#!/usr/bin/env python3
"""
__NAME__TwinModel.py — build the OOPAO objects for the __NAME__ numerical twin.

A pure OOPAO model (no bench data files). The optics (sim, atm) come from
config/__NAME__Twin.yaml; the geometry from the pipeline's SHMs, so it always
matches the pipeline (__NAME__CreateShm.py makes them):

    __NAME__DmMap      the actuator map (1 = an actuator)
    __NAME__WfsRaw     the WFS frame size
    __NAME__WfsSubaMask  Shack-Hartmann: the sub-apertures across (subaSize = frame / that)
    __NAME__SciImg     the science-camera size
    __NAME__M2A        the number of modes (its columns)

    from __NAME__TwinModel import build_model
    model = build_model()          # -> namespace with tel, ngs, dm, wfs, atm, cfg
"""
import os
import types

import numpy as np
import yaml

DAODATA = os.getenv('DAODATA') or os.path.expanduser('~/DAODATA')
CONFIG_PATH = os.path.join(DAODATA, 'config', '__NAME__Twin.yaml')


def shm(name):
    return f'/tmp/__NAME__{name}.im.shm'


def pipeline_geometry(wfsType):
    """wfs / dm / sci blocks of the config, read from the pipeline's SHMs."""
    import dao
    get = lambda name: np.asarray(dao.shm(shm(name)).get_data())      # noqa: E731
    dmMap = get('DmMap').astype(int)
    sizeY, sizeX = get('WfsRaw').shape
    wfs = {'type': wfsType, 'sizeX': sizeX, 'sizeY': sizeY, 'nModes': get('M2A').shape[1]}
    if wfsType == 'shack_hartmann':
        wfs['nbSuba'] = get('WfsSubaMask').shape[0]
        wfs['subaSize'] = sizeX // wfs['nbSuba']
    return {'wfs': wfs,
            'dm': {'nActuators': int(dmMap.sum()), 'map': dmMap.tolist()},
            'sci': {'pixels': get('SciImg').shape[0]}}


def load_config(path=CONFIG_PATH):
    for name in ('DmMap', 'WfsRaw', 'SciImg', 'M2A'):
        if not os.path.exists(shm(name)):
            raise SystemExit(f'{shm(name)} missing: start the pipeline first (__NAME__Start --sim)')
    with open(path) as f:
        cfg = yaml.safe_load(f)
    cfg.update(pipeline_geometry(cfg['wfs']['type']))
    return cfg


def build_model(cfg=None):
    """Instantiate Telescope / Source / DeformableMirror / WFS / Atmosphere."""
    if cfg is None:
        cfg = load_config()

    from OOPAO.Telescope import Telescope
    from OOPAO.Source import Source
    from OOPAO.DeformableMirror import DeformableMirror
    from OOPAO.Atmosphere import Atmosphere
    from OOPAO.Detector import Detector

    wfsType = cfg['wfs']['type']
    sim = cfg['sim']
    atmCfg = cfg['atm']

    # --- Telescope --------------------------------------------------------
    if wfsType == 'shack_hartmann':
        nSubap = cfg['wfs']['nbSuba']
        resolution = sim.get('pupilPixels') or 8 * nSubap
        resolution -= resolution % nSubap            # must divide nSubap
    else:
        nSubap = sim.get('pyrPupilResElements') or 32
        resolution = sim.get('pupilPixels') or 6 * nSubap

    tel = Telescope(resolution=resolution,
                    diameter=sim['telescopeDiameter'],
                    samplingTime=sim['samplingTime'],
                    centralObstruction=sim.get('centralObstruction', 0.0))

    # --- WFS source --------------------------------------------------
    ngs = Source(optBand=sim.get('sourceBand', 'I'),
                 magnitude=sim.get('sourceMagnitude', 8))
    ngs * tel

    # --- Deformable mirror ---------------------------------------------
    # The actuators of dm.map (1 = an actuator), in the order of the DM command:
    # row by row, as the GUIs draw the map. The map spans the pupil diameter,
    # pitch D / (map size - 1) (Fried geometry).
    dmMap = np.asarray(cfg['dm']['map'], dtype=int)
    n = max(dmMap.shape)
    pitch = tel.D / (n - 1)
    rows, cols = np.nonzero(dmMap)
    coordinates = np.column_stack([(cols - (dmMap.shape[1] - 1) / 2) * pitch,
                                   ((dmMap.shape[0] - 1) / 2 - rows) * pitch])
    dm = DeformableMirror(telescope=tel, nSubap=n - 1,
                          mechCoupling=sim.get('mechCoupling', 0.35),
                          coordinates=coordinates, pitch=pitch)

    # --- WFS -----------------------------------------------------------
    if wfsType == 'shack_hartmann':
        from OOPAO.ShackHartmann import ShackHartmann
        wfs = ShackHartmann(nSubap=nSubap,
                            telescope=tel,
                            lightRatio=sim.get('lightRatio', 0.5),
                            n_pixel_per_subaperture=cfg['wfs']['subaSize'],
                            is_geometric=False)
    else:
        from OOPAO.Pyramid import Pyramid
        wfs = Pyramid(nSubap=nSubap,
                      telescope=tel,
                      modulation=sim.get('modulation', 3.0),
                      lightRatio=sim.get('lightRatio', 0.5),
                      n_pix_separation=sim.get('pyrPixSeparation', 8),
                      postProcessing='fullFrame_incidence_flux')
    ngs ** tel * wfs

    # --- Science source + camera (PSF), built after the WFS so the WFS
    #     keeps the ngs wavelength -----------------------------------
    src = Source(optBand=sim.get('sciBand', 'K'),
                 magnitude=sim.get('sourceMagnitude', 8))
    src * tel
    sci_cam = Detector(nRes=cfg['sci']['pixels'],
                       psf_sampling=sim.get('psfSampling', 4),
                       integrationTime=sim['samplingTime'])
    src ** tel * sci_cam
    ngs ** tel * wfs                       # restore WFS propagation

    # --- Atmosphere (turbulence) -------------------------------------
    atm = Atmosphere(telescope=tel,
                     r0=atmCfg['r0'],
                     L0=atmCfg['L0'],
                     fractionalR0=atmCfg.get('fractionalR0', [1.0]),
                     windSpeed=atmCfg.get('windSpeed', [10.0]),
                     windDirection=atmCfg.get('windDirection', [0.0]),
                     altitude=atmCfg.get('altitude', [0.0]))
    atm.initializeAtmosphere(tel)
    if atmCfg.get('seed') is not None:
        atm.generateNewPhaseScreen(seed=atmCfg['seed'])

    model = types.SimpleNamespace(tel=tel, ngs=ngs, src=src, dm=dm, wfs=wfs,
                                  atm=atm, sci_cam=sci_cam, cfg=cfg)

    print(f'__NAME__ twin model: {wfsType}, tel.resolution={tel.resolution}, '
          f'dm.nValidAct={dm.nValidAct}, wfs frame={np.asarray(wfs.cam.frame).shape}, '
          f'wfs.nSignal={getattr(wfs, "nSignal", "n/a")}')
    return model


def modal_basis(model, nModes, kind='KL'):
    """Modes-to-actuator matrix from OOPAO: (dm.nValidAct, nModes).

    'KL' — Karhunen-Loeve basis (needs the atmosphere; statistically ordered).
    'Zernike' — low-order Zernike polynomials projected onto the DM.
    This is a legitimate default M2A; only I2M still needs a real interaction
    matrix before the loop does anything.
    """
    if kind == 'KL':
        from OOPAO.calibration.compute_KL_modal_basis import compute_KL_basis
        M2C = compute_KL_basis(model.tel, model.atm, model.dm, lim=1e-3)
    elif kind == 'Zernike':
        from OOPAO.Zernike import Zernike
        Z = Zernike(model.tel, nModes + 1)
        Z.computeZernike(model.tel)
        M2C = np.linalg.pinv(model.dm.modes[model.tel.pupilLogical, :]) @ Z.modes
    else:
        raise ValueError(f"kind must be 'KL' or 'Zernike', got {kind!r}")
    return np.asarray(M2C)[:, :nModes]


def write_m2a(model, shm_path='/tmp/__NAME__M2A.im.shm', kind='KL'):
    """Compute a default M2A and write it into an existing pipeline SHM."""
    import dao
    shm = dao.shm(shm_path)
    nAct, nCol = shm.get_data().shape
    M2C = modal_basis(model, model.cfg['wfs']['nModes'], kind)
    out = np.zeros((nAct, nCol), dtype=np.float32)
    r, c = min(nAct, M2C.shape[0]), min(nCol, M2C.shape[1])
    out[:r, :c] = M2C[:r, :c]
    shm.set_data(out)
    print(f'wrote {shm_path}  {out.shape}  ({kind} basis, dm.nValidAct={model.dm.nValidAct})')
    return out


EXAMPLES = """examples:
  __NAME__TwinModel.py                  build the model once: checks the configuration,
                                        OOPAO and the pipeline's SHMs (nothing written)
  python3 -c 'from __NAME__TwinModel import build_model; print(build_model().dm.nValidAct)'
"""


if __name__ == '__main__':
    import argparse
    argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    build_model()
