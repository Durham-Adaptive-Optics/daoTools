#!/usr/bin/env python3
"""Record nFrame consecutive frames of a SHM (waiting for each new frame) and
save a width x width ROI centred on (cx, cy) as a FITS cube in
$DAODATA/data/<shm><date>Cube<desc>.fits, with FPS and DIT read from
/tmp/<shm>Fps.im.shm and /tmp/<shm>Dit.im.shm in the header. The progress in
percent is written to /tmp/<shm>Percent.im.shm.

examples:
  daoTakeDataCubeFITS.py /tmp/cam.im.shm 1000 test 64 120 160
  daoTakeDataCubeFITS.py /tmp/sci.im.shm 500 psf 128 256 256
"""
import argparse
import sys


def main(argv=None):
    """Parse the command line, record the cube and save it."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("shm", help="SHM to record (2-D frames)")
    parser.add_argument("nFrame", type=int, help="number of frames to record")
    parser.add_argument("desc", help="free text appended to the file name")
    parser.add_argument("width", type=int, help="side of the square ROI saved (pixels)")
    parser.add_argument("cx", type=int, help="ROI centre along the first axis (row)")
    parser.add_argument("cy", type=int, help="ROI centre along the second axis (column)")
    args = parser.parse_args(argv)

    import os
    import time
    import numpy as np
    import astropy.io.fits as fits
    import dao

    nFrame = args.nFrame
    desc = args.desc
    width = args.width
    cx = args.cx
    cy = args.cy
    baseName = args.shm.split('/')[-1].split('.')[0]

    shm = dao.shm(args.shm)
    shmp = dao.shm(f"/tmp/{baseName}Percent.im.shm", np.zeros((1, 1)).astype(np.uint32))
    frame = shm.get_data()
    dataSize = frame.shape
    dataType = frame.dtype

    dataCube = np.zeros((nFrame, dataSize[0], dataSize[1])).astype(dataType)

    for k in range(nFrame):
        sys.stdout.write(f"\racquiring... {k+1}/{nFrame}")
        sys.stdout.flush()
        dataCube[k, :, :] = shm.get_data(check=True)
        shmp.set_data(shmp.get_data()*0+np.uint32(100*(k+1)/nFrame))
    print('\n')

    # Saving data to FITS file
    data = dataCube[:, cx-int(width/2):cx+int(width/2), cy-int(width/2):cy+int(width/2)]
    dit = dao.shm(f"/tmp/{baseName}Dit.im.shm", np.zeros((1, 1)).astype(np.uint32))
    fps = dao.shm(f"/tmp/{baseName}Fps.im.shm", np.zeros((1, 1)).astype(np.uint32))

    time_stamp = time.strftime("%Y-%m-%d%T%H_%M_%S", time.localtime())

    hdu = fits.PrimaryHDU(data)

    header = hdu.header
    header['FPS'] = fps.get_data()[0, 0]
    header['DIT'] = dit.get_data()[0, 0]
    header['Nframes'] = nFrame
    header['ROI'] = width
    header['CX'] = cx
    header['CY'] = cy

    hdul = fits.HDUList([hdu])

    filename = f"{os.getenv('DAODATA')}/data/{baseName}{time_stamp}Cube{desc}.fits"
    print(f"saving in {filename}")
    hdul.writeto(filename, overwrite=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
