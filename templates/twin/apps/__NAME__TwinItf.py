#!/usr/bin/env python3
"""
__NAME__TwinItf.py — DAO shared-memory bridge for the __NAME__ numerical twin.

The only place the twin touches DAO.

    read  /tmp/__NAME__DmCmd.im.shm   -> dm.coefs  (clipped to +-sim.dmClip, as a real DM
                                         saturates, then x sim.dmCommandUnit: unit -> m)
    write wfs.cam.frame               -> /tmp/__NAME__WfsRaw.im.shm  (uint16)
    write sci_cam.frame               -> /tmp/__NAME__SciImg.im.shm  (float32 PSF)

The pipeline (daoNewPipeline.py output) creates these SHM segments; run
__NAME__CreateShm.py there first.
"""
import time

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
    def __init__(self, model, wfs_flux=5.0e3):
        self.model = model
        self.wfs_flux = wfs_flux          # peak counts the brightest pixel maps to
        # the DM command's unit in meters of OPD per actuator (1e-6: micrometers)
        self.dm_unit = float(model.cfg['sim'].get('dmCommandUnit', 4e-6))
        clip = model.cfg['sim'].get('dmClip', 1.0)
        self.dm_clip = float(clip) if clip else None       # None: never clipped
        self.saturated = 0                                 # actuators clipped in the last command

        # the headers only (dao.shm_info: no mapping, nothing written): present, ready,
        # and the frames' shapes
        info = {p: dao.shm_info(p) for p in (DM_CMD, WFS_RAW, SCI_IMG)}
        for path in (DM_CMD, WFS_RAW):
            if info[path] is None:
                raise RuntimeError(f'{path} missing or not ready — run __NAME__CreateShm.py '
                                   'in the pipeline first')

        self.shm_dm = dao.shm(DM_CMD)
        # take this handle's semaphore now: a command posted before the first wait
        # (the pipeline answering the first frame) then still counts
        _ = self.shm_dm.sem
        self._cmd_count = self.shm_dm.get_counter()
        self.shm_wfs = dao.shm(WFS_RAW)
        self._wfs_shape = tuple(info[WFS_RAW]['shape'])
        self.shm_sci = dao.shm(SCI_IMG) if info[SCI_IMG] is not None else None
        self._sci_shape = tuple(info[SCI_IMG]['shape']) if self.shm_sci else None

    def read_dm_coefs(self, timeout=1.0):
        """Wait for a DM command newer than the last WFS frame written; False on timeout.

        Every write to a DM channel posts __NAME__DmCmd (the combiner), so posts can
        queue up on the semaphore (pokes, a disturbance). Waiting for the counter
        to pass the one seen when the frame was written drains them: each step is
        the answer to the previous frame, and the loop delay stays one frame.
        """
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            data = self.shm_dm.get_data(check=True, timeout=left)
            if data is None:
                return False
            if self.shm_dm.get_counter() > self._cmd_count:
                break
        coefs = np.asarray(data, dtype=np.float64).ravel()
        nValid = self.model.dm.nValidAct
        if coefs.size != nValid:
            fixed = np.zeros(nValid)
            fixed[:min(nValid, coefs.size)] = coefs[:min(nValid, coefs.size)]
            coefs = fixed
        if self.dm_clip is not None:
            self.saturated = int(np.count_nonzero(np.abs(coefs) > self.dm_clip))
            coefs = np.clip(coefs, -self.dm_clip, self.dm_clip)
        self.model.dm.coefs = coefs * self.dm_unit
        return True

    def write_wfs_image(self):
        frame = _fit_to_shape(self.model.wfs.cam.frame, self._wfs_shape)
        mx = frame.max()
        if mx > 0:
            frame = frame / mx * self.wfs_flux
        self._cmd_count = self.shm_dm.get_counter()       # the command answering this frame comes after
        self.shm_wfs.set_data(np.ascontiguousarray(
            np.clip(frame, 0, 65535).astype(np.uint16)))

    def write_sci_image(self):
        if self.shm_sci is None:
            return
        frame = _fit_to_shape(self.model.sci_cam.frame, self._sci_shape)
        self.shm_sci.set_data(np.ascontiguousarray(frame.astype(np.float32)))
