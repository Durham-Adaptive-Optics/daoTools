#!/usr/bin/env python3
"""
__NAME__Twin.py — __NAME__ numerical twin, bench-simulator loop.

Equivalent of rama/twin/ramatwin_dao.py. No AO loop here: the twin only plays
the optical bench. Each iteration it

  1. waits for a new DM command on /tmp/__NAME__DmCmd.im.shm
  2. (optionally) advances the turbulence one step
  3. propagates  ngs ** [atm] * tel * dm * wfs   and   src ** [atm] * tel * dm * sci_cam
  4. writes wfs.cam.frame -> /tmp/__NAME__WfsRaw.im.shm
     and   sci_cam.frame -> /tmp/__NAME__SciImg.im.shm

Run it as the WFS source for the pipeline: the pipeline's __NAME__Start launches
this by default; with '-sim' it does not, and you start this twin yourself
(here or on another host sharing the SHM).

Turbulence starts OFF (atm.enable in the config). Toggle it at runtime with
__NAME__TwinSetAtm.py (via /tmp/__NAME__TwinAtmEnable.im.shm and
/tmp/__NAME__TwinAtmR0.im.shm), or pass --atm to start with it on.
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


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-n', '--nloop', type=int, default=-1, help='iterations (-1 = infinite)')
    ap.add_argument('--atm', action='store_true', help='start with turbulence enabled')
    ap.add_argument('--no-m2a', action='store_true',
                    help='do not populate the pipeline M2A with a default KL basis')
    ap.add_argument('--print-every', type=int, default=10)
    args = ap.parse_args()

    model = build_model()
    tel, ngs, src = model.tel, model.ngs, model.src
    dm, wfs, atm, sci_cam = model.dm, model.wfs, model.atm, model.sci_cam

    itf = TwinItf(model)

    if not args.no_m2a:
        try:
            write_m2a(model)
        except Exception as e:                       # noqa: BLE001 - best effort
            print(f'twin: could not populate M2A ({e})')

    # runtime control SHMs (created here if the pipeline did not)
    atm_default = 1 if (args.atm or model.cfg['atm'].get('enable')) else 0
    enable = dao.shm(ATM_ENABLE, np.array([[atm_default]], dtype=np.uint32)) \
        if not os.path.exists(ATM_ENABLE) else dao.shm(ATM_ENABLE)
    r0shm = dao.shm(ATM_R0, np.array([[atm.r0]], dtype=np.float32)) \
        if not os.path.exists(ATM_R0) else dao.shm(ATM_R0)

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
            sys.stdout.write(f'\r[{i}] waiting for DM command...            ')
            sys.stdout.flush()
            continue

        t0 = time.perf_counter()
        atm_on = bool(np.asarray(enable.get_data()).ravel()[0])
        if atm_on:
            new_r0 = float(np.asarray(r0shm.get_data()).ravel()[0])
            if new_r0 > 0 and abs(new_r0 - atm.r0) > 1e-6:
                atm.r0 = new_r0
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
                f'max|dm|={np.max(np.abs(dm.coefs)):.3e}  '
                f'max(wfs)={np.max(wfs.cam.frame):.3e}  '
                f'max(sci)={np.max(sci_cam.frame):.3e}   ')
            sys.stdout.flush()
        i += 1

    print('\n__NAME__ twin stopped.')


if __name__ == '__main__':
    main()
