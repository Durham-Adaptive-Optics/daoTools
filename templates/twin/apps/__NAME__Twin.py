#!/usr/bin/env python3
"""
__NAME__Twin.py — __NAME__ numerical twin, bench-simulator loop.

No AO loop here: the twin only plays the optical bench. Each iteration it

  1. waits for a new DM command on /tmp/__NAME__DmCmd.im.shm
  2. (optionally) advances the turbulence one step
  3. propagates  ngs ** [atm] * tel * dm * wfs   and   src ** [atm] * tel * dm * sci_cam
  4. writes wfs.cam.frame -> /tmp/__NAME__WfsRaw.im.shm
     and   sci_cam.frame -> /tmp/__NAME__SciImg.im.shm

At start-up it writes a KL basis into the pipeline's __NAME__M2A when that is
still zero (no saved calibration); --no-m2a: never.

Run it as the WFS source for the pipeline: the pipeline's __NAME__Start launches
this by default; with '-sim' it does not, and you start this twin yourself
(here or on another host sharing the SHM).

Turbulence starts OFF (atm.enable in the config). Control it while it runs with
__NAME__TwinCtrl.py or __NAME__TwinSetAtm.py, through /tmp/__NAME__TwinAtmEnable.im.shm
(on / off), __NAME__TwinAtmR0 (r0 [m]), __NAME__TwinAtmWind (wind speed [m/s]) and
__NAME__TwinAtmSeed (changed: a new phase screen); --atm starts with it on.
"""
import argparse
import os
import sys
import time

import dao
import numpy as np

os.nice(5)

from __NAME__TwinModel import build_model, write_m2a
from __NAME__TwinItf import TwinItf

ATM_ENABLE = '/tmp/__NAME__TwinAtmEnable.im.shm'
ATM_R0 = '/tmp/__NAME__TwinAtmR0.im.shm'
ATM_WIND = '/tmp/__NAME__TwinAtmWind.im.shm'   # [m/s] the first layer's; the others keep their ratio
ATM_SEED = '/tmp/__NAME__TwinAtmSeed.im.shm'   # changed: a new phase screen, from this seed


EXAMPLES = """examples:
  __NAME__TwinStart                     the usual way: in its tmux session
  __NAME__Twin.py --atm                 here, turbulence on
  __NAME__Twin.py -n 100 --no-m2a       100 steps, M2A left alone
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, epilog=EXAMPLES,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-n', '--nloop', type=int, default=-1, help='iterations (-1 = infinite)')
    ap.add_argument('--atm', action='store_true', help='start with turbulence enabled')
    ap.add_argument('--no-m2a', action='store_true',
                    help='never write the KL basis into the pipeline M2A')
    ap.add_argument('--print-every', type=int, default=10)
    args = ap.parse_args()

    model = build_model()
    tel, ngs, src = model.tel, model.ngs, model.src
    dm, wfs, atm, sci_cam = model.dm, model.wfs, model.atm, model.sci_cam

    itf = TwinItf(model)

    # the KL basis into M2A only when the pipeline has none: a basis computed again
    # may differ (signs, rotations within degenerate modes) and no longer match a
    # saved interaction matrix. __NAME__Start loads the calibrated M2A first.
    if not args.no_m2a:
        try:
            if np.any(dao.shm('/tmp/__NAME__M2A.im.shm').get_data()):
                print('twin: __NAME__M2A already set (the saved calibration), not written')
            else:
                write_m2a(model)
        except Exception as e:                       # noqa: BLE001 - best effort
            print(f'twin: could not populate M2A ({e})')

    # runtime control SHMs, (re)created at each start: turbulence as asked
    # (--atm or atm.enable), r0 of the config, whatever a previous run left
    atm_default = 1 if (args.atm or model.cfg['atm'].get('enable')) else 0
    enable = dao.shm(ATM_ENABLE, np.array([[atm_default]], dtype=np.uint32))
    r0shm = dao.shm(ATM_R0, np.array([[atm.r0]], dtype=np.float32))
    wind0 = np.asarray(atm.windSpeed, dtype=float)
    windshm = dao.shm(ATM_WIND, np.array([[wind0[0]]], dtype=np.float32))
    seed0 = int(model.cfg['atm'].get('seed') or 0)
    seedshm = dao.shm(ATM_SEED, np.array([[seed0]], dtype=np.uint32))
    wind, seed = float(wind0[0]), seed0

    tel.resetOPD()
    dm.coefs = 0
    ngs ** tel * dm * wfs
    src ** tel * dm * sci_cam
    itf.write_wfs_image()
    itf.write_sci_image()

    print(f'__NAME__ twin started (nloop={args.nloop}, atm={"on" if atm_default else "off"}). '
          'Waiting for DM commands...')
    i = 0
    while args.nloop < 0 or i < args.nloop:
        if not itf.read_dm_coefs():
            # no command for a second: the pipeline (re)started or missed the frame;
            # write the frame again so that the chain goes on
            itf.write_wfs_image()
            sys.stdout.write(f'\r[{i}] waiting for DM command...            ')
            sys.stdout.flush()
            continue

        t0 = time.perf_counter()
        atm_on = bool(np.asarray(enable.get_data()).ravel()[0])
        if atm_on:
            new_r0 = float(np.asarray(r0shm.get_data()).ravel()[0])
            if new_r0 > 0 and abs(new_r0 - atm.r0) > 1e-6:
                atm.r0 = new_r0
            new_wind = float(np.asarray(windshm.get_data()).ravel()[0])
            if new_wind > 0 and abs(new_wind - wind) > 1e-6 and wind0[0] > 0:
                atm.windSpeed = list(wind0 * (new_wind / wind0[0]))
                wind = new_wind
            new_seed = int(np.asarray(seedshm.get_data()).ravel()[0])
            if new_seed != seed:
                atm.generateNewPhaseScreen(seed=new_seed)
                seed = new_seed
            atm.update()
            ngs ** atm * tel * dm * wfs
            src ** atm * tel * dm * sci_cam
        else:
            ngs ** tel * dm * wfs
            src ** tel * dm * sci_cam

        itf.write_wfs_image()
        itf.write_sci_image()

        if i % args.print_every == 0:
            dt_ms = (time.perf_counter() - t0) * 1e3
            sys.stdout.write(
                f'\r[{i}] atm={"on " if atm_on else "off"} '
                f'dm->wfs/sci {dt_ms:7.1f} ms  '
                f'max|cmd|={np.max(np.abs(dm.coefs)) / itf.dm_unit:.3f}  '
                f'saturated={itf.saturated}  '
                f'max(wfs)={np.max(wfs.cam.frame):.3e}  '
                f'max(sci)={np.max(sci_cam.frame):.3e}   ')
            sys.stdout.flush()
        i += 1

    print('\n__NAME__ twin stopped.')


if __name__ == '__main__':
    main()
