#!/usr/bin/env python3
"""
__NAME__TwinModel.py — build the OOPAO objects for the __NAME__ numerical twin.

A pure OOPAO model (no bench data files) built entirely from config/__NAME__Twin.yaml.
It knows nothing about DAO — the SHM I/O lives in __NAME__TwinItf.py.

    from __NAME__TwinModel import build_model
    model = build_model()          # -> namespace with tel, ngs, dm, wfs, atm, cfg
"""
import os
import types

import numpy as np
import yaml

CONFIG_PATH = os.getenv('DAODATA', os.getcwd()) + '/config/__NAME__Twin.yaml'


def load_config(path=CONFIG_PATH):
    with open(path) as f:
        return yaml.safe_load(f)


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
    dmMap = np.asarray(cfg['dm'].get('map') or [], dtype=int)
    if dmMap.ndim == 2 and dmMap.sum() > 0:
        n = max(dmMap.shape)
        pitch = tel.D / (n - 1)
        rows, cols = np.nonzero(dmMap)
        coordinates = np.column_stack([(cols - (dmMap.shape[1] - 1) / 2) * pitch,
                                       ((dmMap.shape[0] - 1) / 2 - rows) * pitch])
        dm = DeformableMirror(telescope=tel, nSubap=n - 1,
                              mechCoupling=sim.get('mechCoupling', 0.35),
                              coordinates=coordinates, pitch=pitch)
    else:                                   # no map: a square grid across the pupil
        nActDiam = int(round(np.sqrt(cfg['dm']['nActuators'])))
        dm = DeformableMirror(telescope=tel,
                              nSubap=nActDiam - 1,
                              mechCoupling=sim.get('mechCoupling', 0.35))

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
                      n_pix_separation=sim.get('pyrPixSeparation', 2),
                      postProcessing='fullFrame_incidence_flux')
    ngs ** tel * wfs

    # --- Science source + camera (PSF), built after the WFS so the WFS
    #     keeps the ngs wavelength -----------------------------------
    src = Source(optBand=sim.get('sciBand', 'K'),
                 magnitude=sim.get('sourceMagnitude', 8))
    src * tel
    sci_cam = Detector(nRes=cfg['sci']['pixels'],
                       psf_sampling=cfg['sci'].get('psfSampling', 4),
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


if __name__ == '__main__':
    build_model()
