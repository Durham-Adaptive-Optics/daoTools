"""
daoToolsLib.py — generic helpers for DAO AO pipelines.

Instrument-agnostic building blocks shared by generated pipelines (see
daoNewPipeline.py) and hand-written ones: frame grabbing, pyramid valid-pixel
selection, pupil intersection/union, DM interaction-matrix acquisition (modal
and zonal), and edge-actuator slaving.

Every function takes plain ``dao.shm`` objects, so nothing here is tied to a
particular project. Each wait for a new frame is on the handle's own semaphore
(daoBase's automatic semaphores): any number of these readers can run next to
the real-time processes without taking their semaphore.
"""
import sys

import numpy as np

FRESH_SKIP = 2          # frames after a DM command before one shows it (frame in flight + 1)


def _wait_counter(camera, target, timeout=2.0):
    """Wait until the SHM counter reaches ``target``; TimeoutError if no frame comes."""
    while camera.get_counter() < target:
        if camera.get_data(check=True, timeout=timeout) is None:
            raise TimeoutError(f'no new frame in {timeout} s: is the source running?')


def wait_fresh(camera, skip=FRESH_SKIP):
    """Return once ``skip`` frames were written after the call.

    Counts on the SHM counter, not on semaphore posts: posts queue up while
    nobody reads (a pause, a computation), so waiting for N posts may return
    frames older than the call.
    """
    _wait_counter(camera, camera.get_counter() + skip)


def get_data(camera, skip=FRESH_SKIP):
    """A frame written after the call (``skip`` frames later), as float32."""
    wait_fresh(camera, skip)
    return camera.get_data().astype(np.float32)


def get_data_normalized(camera, skip=FRESH_SKIP):
    """As get_data, sum-normalised to 1."""
    frame = get_data(camera, skip)
    total = np.sum(frame)
    return frame / total if total else frame


def average(camera, n, normalized=False, skip=FRESH_SKIP):
    """Mean of ``n`` consecutive frames, the first ``skip`` frames after the call
    dropped (the ones in flight). ``normalized``: each frame sum-normalised."""
    wait_fresh(camera, skip)
    acc, last = None, camera.get_counter()
    for k in range(n):
        if k:
            _wait_counter(camera, last + 1)                 # the next frame
            last = camera.get_counter()
        frame = camera.get_data().astype(np.float64)
        if normalized:
            total = frame.sum()
            frame = frame / total if total else frame
        acc = frame if acc is None else acc + frame
    return (acc / n).astype(np.float32)


def select_valid_pixels(dmCmd, camera, threshold=0.75, n_iter=1000, amp=0.3):
    """Poke the DM with random commands and keep pixels lit above ``threshold``.

    Returns a boolean map; each 2x2 quadrant is normalised independently, which
    is what a 2x2-pupil pyramid frame wants.
    """
    acc = np.zeros(camera.get_data().shape, dtype=np.float32)
    sx, sy = acc.shape
    nAct = dmCmd.get_data().shape[0]
    for _ in range(n_iter):
        dmCmd.set_data((np.random.rand(nAct, 1) * 2 * amp - amp).astype(np.float32))
        acc += get_data_normalized(camera)
    for j in range(2):
        for k in range(2):
            q = acc[j * sx // 2:(j + 1) * sx // 2, k * sy // 2:(k + 1) * sy // 2]
            m = np.max(q)
            if m:
                q /= m
    dmCmd.set_data(dmCmd.get_data() * 0)
    return acc > threshold


def _cog(tab):
    nx, ny = tab.shape
    xx, yy = np.mgrid[0:nx, 0:ny]
    s = np.sum(tab)
    if s == 0:
        return nx // 2, ny // 2
    return int(round(np.sum(tab * xx) / s)), int(round(np.sum(tab * yy) / s))


def _pupil_reduce(valid_pix_map, op):
    nx, ny = valid_pix_map.shape
    out = None
    for i in range(2):
        for j in range(2):
            sub = valid_pix_map[i * nx // 2:(i + 1) * nx // 2, j * ny // 2:(j + 1) * ny // 2]
            cx, cy = _cog(sub)
            sub = np.roll(sub, (nx // 4) - cx, axis=0)
            sub = np.roll(sub, (ny // 4) - cy, axis=1)
            out = (sub > 0) if out is None else op(out, sub > 0)
    return out


def get_pupil_intersection(valid_pix_map):
    """Boolean AND of the 4 recentred pyramid quadrants."""
    return _pupil_reduce(valid_pix_map, np.logical_and)


def get_pupil_union(valid_pix_map):
    """Boolean OR of the 4 recentred pyramid quadrants."""
    return _pupil_reduce(valid_pix_map, np.logical_or)


def _push_pull(dmCmd, camera, cmd, n, normalized, skip):
    """(mean frame with +cmd - mean frame with -cmd) / 2, flattened."""
    dmCmd.set_data(cmd)
    push = average(camera, n, normalized, skip)
    dmCmd.set_data(-cmd)
    pull = average(camera, n, normalized, skip)
    return ((push - pull) / 2).ravel()


def calibration_modal(m2c, dmCmd, camera, n_avg=100, amp=0.1, normalized=True,
                      boost_low_order=True, progress=None, skip=FRESH_SKIP):
    """Push-pull interaction matrix over the columns of ``m2c``.

    Returns imat of shape (camera size, nModes), per unit of mode amplitude.
    ``boost_low_order`` raises the amplitude / averaging for the first modes
    (tip/tilt/focus). ``progress(i, n)`` is called once per mode if given.
    ``skip``: frames dropped after each command (its latency, in frames).
    """
    nModes = m2c.shape[1]
    imat = np.zeros((camera.get_data().size, nModes), dtype=np.float32)
    for i in range(nModes):
        if progress:
            progress(i + 1, nModes)
        sys.stdout.write(f"\rmode {i + 1}/{nModes}")
        sys.stdout.flush()
        a, n = amp, n_avg
        if boost_low_order:
            if i < 2:
                a, n = 5 * amp, int(20 * n_avg)
            elif i < 25:
                a, n = 2 * amp, int(np.sqrt(25.0 / (i + 1)) * n_avg)
        col = (m2c[:, i:i + 1] * a).astype(np.float32)
        imat[:, i] = _push_pull(dmCmd, camera, col, n, normalized, skip) / a
    dmCmd.set_data(np.zeros_like(dmCmd.get_data()))
    print()
    return imat


def calibration_zonal(dmCmd, camera, n_avg=20, amp=0.015, normalized=True, progress=None,
                      skip=FRESH_SKIP):
    """Push-pull interaction matrix, one actuator at a time: (camera size, nAct)."""
    zero = np.zeros_like(dmCmd.get_data(), dtype=np.float32)
    nAct = zero.shape[0]
    imat = np.zeros((camera.get_data().size, nAct), dtype=np.float32)
    for i in range(nAct):
        if progress:
            progress(i + 1, nAct)
        sys.stdout.write(f"\ractuator {i + 1}/{nAct}")
        sys.stdout.flush()
        cmd = zero.copy()
        cmd[i, :] = amp
        imat[:, i] = _push_pull(dmCmd, camera, cmd, n_avg, normalized, skip) / amp
    dmCmd.set_data(zero)
    print()
    return imat


def imat_valid_pixels(imat, valid_pix_map):
    """Keep only the rows of ``imat`` where ``valid_pix_map`` is set."""
    mask = np.asarray(valid_pix_map).flatten().astype(bool)
    return np.asarray(imat)[mask, :]


def build_slaving_matrix(dm_map):
    """Slave each edge actuator to its nearest inner neighbour.

    Returns an (nAct, nAct) matrix; nAct = number of valid actuators in
    ``dm_map`` (column-major, bottom-to-top ordering, matching dao DM maps).
    """
    dm_map = np.asarray(dm_map)
    nAct = int(np.sum(dm_map))
    S = np.eye(nAct)

    index_map = np.full(dm_map.shape, -1, dtype=int)
    idx = 0
    for col in range(dm_map.shape[1]):
        for row in range(dm_map.shape[0] - 1, -1, -1):
            if dm_map[row, col] == 1:
                index_map[row, col] = idx
                idx += 1

    edge, inner = [], []
    h, w = dm_map.shape
    for y in range(h):
        for x in range(w):
            if dm_map[y, x] == 0:
                continue
            is_edge = (y in (0, h - 1) or x in (0, w - 1)
                       or dm_map[y - 1, x] == 0 or dm_map[y + 1, x] == 0
                       or dm_map[y, x - 1] == 0 or dm_map[y, x + 1] == 0)
            (edge if is_edge else inner).append((index_map[y, x], x, y))

    for e_idx, ex, ey in edge:
        _, best = min(((np.hypot(ex - ix, ey - iy), j) for j, ix, iy in inner),
                      default=(None, None))
        if best is not None:
            S[e_idx, e_idx] = 0.0
            S[e_idx, best] = 1.0
    return S
