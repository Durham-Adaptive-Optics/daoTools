#!/usr/bin/env python3
"""
__NAME__TwinItf.py — DAO shared-memory bridge for the __NAME__ numerical twin.

Equivalent of rama/twin/rama_dao_itf.py: the only place the twin touches DAO.

    read  /tmp/__NAME__DmCmd.im.shm   -> dm.coefs
    write wfs.cam.frame               -> /tmp/__NAME__WfsRaw.im.shm  (uint16)
    write sci_cam.frame               -> /tmp/__NAME__SciImg.im.shm  (float32 PSF)

The pipeline (daoNewPipeline.py output) creates these SHM segments; run
__NAME__CreateShm.py there first.
"""
import os

import dao
import numpy as np

DM_CMD = '/tmp/__NAME__DmCmd.im.shm'
WFS_RAW = '/tmp/__NAME__WfsRaw.im.shm'
SCI_IMG = '/tmp/__NAME__SciImg.im.shm'


def _fit_to_shape(frame, shape):
    """Centre-crop or centre-pad ``frame`` to ``shape`` (no interpolation)."""
    frame = np.asarray(frame, dtype=np.float64)
    out = np.zeros(shape, dtype=np.float64)
    nr = min(frame.shape[0], shape[0])
    nc = min(frame.shape[1], shape[1])
    sr = (frame.shape[0] - nr) // 2
    sc = (frame.shape[1] - nc) // 2
    dr = (shape[0] - nr) // 2
    dc = (shape[1] - nc) // 2
    out[dr:dr + nr, dc:dc + nc] = frame[sr:sr + nr, sc:sc + nc]
    return out


class TwinItf:
    def __init__(self, model, wfs_flux=5.0e3, dm_cmd_sem=3):
        self.model = model
        self.wfs_flux = wfs_flux          # peak counts the brightest pixel maps to
        self.dm_cmd_sem = dm_cmd_sem

        for path in (DM_CMD, WFS_RAW):
            if not os.path.exists(path):
                raise RuntimeError(f'{path} missing — run __NAME__CreateShm.py in the pipeline first')

        self.shm_dm = dao.shm(DM_CMD)
        self.shm_wfs = dao.shm(WFS_RAW)
        self._wfs_shape = self.shm_wfs.get_data().shape
        self.shm_sci = dao.shm(SCI_IMG) if os.path.exists(SCI_IMG) else None
        self._sci_shape = self.shm_sci.get_data().shape if self.shm_sci else None

        nValid = model.dm.nValidAct
        nAct = model.cfg['dm']['nActuators']
        if nValid != nAct:
            print(f'WARNING: twin dm.nValidAct={nValid} != config nActuators={nAct}. '
                  f'DM commands are resized to run the wiring; see "Matching the pipeline '
                  f'geometry" in README.md to compute a consistent I2M/M2A.')

    def read_dm_coefs(self, timeout=1.0):
        data = self.shm_dm.get_data(check=True, semNb=self.dm_cmd_sem, timeout=timeout)
        if data is None:
            return False
        coefs = np.asarray(data, dtype=np.float64).ravel()
        nValid = self.model.dm.nValidAct
        if coefs.size != nValid:
            fixed = np.zeros(nValid)
            fixed[:min(nValid, coefs.size)] = coefs[:min(nValid, coefs.size)]
            coefs = fixed
        self.model.dm.coefs = coefs
        return True

    def write_wfs_image(self):
        frame = _fit_to_shape(self.model.wfs.cam.frame, self._wfs_shape)
        mx = frame.max()
        if mx > 0:
            frame = frame / mx * self.wfs_flux
        self.shm_wfs.set_data(np.ascontiguousarray(
            np.clip(frame, 0, 65535).astype(np.uint16)))

    def write_sci_image(self):
        if self.shm_sci is None:
            return
        frame = _fit_to_shape(self.model.sci_cam.frame, self._sci_shape)
        self.shm_sci.set_data(np.ascontiguousarray(frame.astype(np.float32)))
