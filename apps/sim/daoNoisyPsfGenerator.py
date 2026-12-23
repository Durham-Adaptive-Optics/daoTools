#!/usr/bin/env python3
"""Simulate a camera: writes a 512x512 uint16 Gaussian PSF, randomly shifted
by up to +/-5 pixels and with Gaussian noise, into /tmp/psf.im.shm (created
or recreated), at a fixed frame rate until Ctrl-C.

examples:
  daoNoisyPsfGenerator.py
  daoNoisyPsfGenerator.py --rate 10
  daoNoisyPsfGenerator.py -r 500
"""

import argparse
import sys
import time


def main(argv=None):
    """Parse the command line and generate frames until Ctrl-C."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-r", "--rate", type=float, default=100.0,
                        help="frames per second; the real rate may be lower "
                             "if a frame takes longer to compute (default: %(default)s)")
    args = parser.parse_args(argv)
    if args.rate <= 0:
        parser.error("--rate must be > 0")

    # no BLAS needed: avoid numpy spawning one spinning thread per core at import
    import os
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    import numpy as np
    import dao

    # Define the size of the image
    image_size = 512
    # create SHM
    shm = dao.shm('/tmp/psf.im.shm', np.zeros((image_size, image_size)).astype(np.uint16))

    # Create a 2D grid of coordinates
    x = np.linspace(-1, 1, image_size)
    y = np.linspace(-1, 1, image_size)
    x, y = np.meshgrid(x, y)

    # Define the point spread function (PSF) as a 2D Gaussian
    sigma = 0.1  # Standard deviation of the Gaussian
    psf = np.exp(-(x**2 + y**2) / (2 * sigma**2))

    # Normalize the PSF to the max of uint16
    psf *= (2**16 - 1) / np.max(psf)
    psf = psf.astype(np.float32)

    rng = np.random.default_rng()
    psf_shifted = np.zeros_like(psf)

    def shift_int(dst, src, dy, dx):
        """dst = src shifted by whole pixels (dy, dx), zero-filled (as
        scipy.ndimage.shift with mode='constant', without its spline cost)."""
        dst[...] = 0
        ny, nx = src.shape
        dst[max(dy, 0):ny + min(dy, 0), max(dx, 0):nx + min(dx, 0)] = \
            src[max(-dy, 0):ny + min(-dy, 0), max(-dx, 0):nx + min(-dx, 0)]

    period = 1.0 / args.rate
    next_t = time.monotonic()
    try:
        while 1:
            # Randomly shift the PSF by a few pixels (~5 pixels)
            shift_x = int(rng.integers(-5, 6))
            shift_y = int(rng.integers(-5, 6))
            shift_int(psf_shifted, psf, shift_y, shift_x)

            # Add noise to the image
            noise_level = 10
            noise = noise_level * rng.standard_normal((image_size, image_size), dtype=np.float32)

            # Create the noisy PSF image
            psf_noisy = psf_shifted + noise

            # Clip values to the valid range of uint16
            psf_noisy = np.clip(psf_noisy, 0, 2**16 - 1)

            # Convert to uint16
            shm.set_data(psf_noisy.astype(np.uint16))

            # pace to the requested rate (no catch-up burst if late)
            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_t = time.monotonic()
    except KeyboardInterrupt:
        print("")
    return 0


if __name__ == "__main__":
    sys.exit(main())
