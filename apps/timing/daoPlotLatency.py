#!/usr/bin/env python3
"""Read nData consecutive values of a latency SHM (element [0, 0], in us,
waiting for each new frame) and plot their histogram and time series with
the mean and +/-1 std (jitter).

examples:
  daoPlotLatency.py 10000 /tmp/latency.im.shm
  daoPlotLatency.py 100000 /tmp/loopLatency.im.shm
"""

import argparse
import sys


def main(argv=None):
    """Parse the command line, record the latencies and plot them."""
    parser = argparse.ArgumentParser(
        description=__doc__[:__doc__.index("examples:")].strip(),
        epilog=__doc__[__doc__.index("examples:"):],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("nData", type=int, help="number of frames to read")
    parser.add_argument("shm", help="latency SHM (value in us at [0, 0])")
    args = parser.parse_args(argv)

    import numpy as np
    import dao
    import matplotlib.pyplot as plt
    from tqdm import tqdm

    nData = args.nData

    latencyShm = dao.shm(args.shm)
    latency = np.zeros(nData)

    # Use tqdm for the progress bar
    for k in tqdm(range(nData), desc="Reading Latency"):
        latency[k] = latencyShm.get_data(check=True)[0, 0]

    # Calculate statistics
    mean_latency = np.mean(latency)
    std_latency = np.std(latency)

    plt.ion()
    # --- Histogram Plot ---
    plt.figure(figsize=(10, 6))
    n, bins, patches = plt.hist(latency, bins=1000, edgecolor='black', alpha=0.7)

    # Add average and std lines
    plt.axvline(mean_latency, color='red', linestyle='dashed', linewidth=2, label=f'Mean = {mean_latency:.2f} us')
    plt.axvline(mean_latency + std_latency, color='green', linestyle='dotted', linewidth=2, label=f'+1 STD = {mean_latency + std_latency:.2f} us')
    plt.axvline(mean_latency - std_latency, color='green', linestyle='dotted', linewidth=2, label=f'-1 STD = {mean_latency - std_latency:.2f} us')

    # Add jitter text
    plt.text(0.95, 0.95, f'Jitter = {std_latency:.2f} us', 
             horizontalalignment='right', verticalalignment='top', 
             transform=plt.gca().transAxes, 
             fontsize=12, bbox=dict(facecolor='white', alpha=0.7, edgecolor='black'))

    # Titles and labels
    plt.title(f'Latency Histogram for {nData} frames')
    plt.xlabel('Latency (us)')
    plt.ylabel('Frequency')
    plt.legend()
    plt.grid(True, linestyle='--', alpha=0.6)

    # --- Time Series Scatter Plot ---
    plt.figure(figsize=(12, 6))
    plt.plot(latency, marker='o', linestyle='None', markersize=2, alpha=0.7)

    plt.axhline(mean_latency, color='red', linestyle='dashed', linewidth=2, label=f'Mean = {mean_latency:.2f} us')
    plt.axhline(mean_latency + std_latency, color='green', linestyle='dotted', linewidth=2, label=f'+1 STD = {mean_latency + std_latency:.2f} us')
    plt.axhline(mean_latency - std_latency, color='green', linestyle='dotted', linewidth=2, label=f'-1 STD = {mean_latency - std_latency:.2f} us')

    plt.title(f'Latency Over Time for {nData} frames')
    plt.xlabel('Frame Index')
    plt.ylabel('Latency (us)')
    plt.legend()
    plt.grid(True, linestyle='--', alpha=0.6)
    # plain script: keep the windows open; interactive (python -i, IPython
    # %run): return at once with the figures live and `latency` available
    if not (sys.flags.interactive or 'IPython' in sys.modules):
        plt.show(block=True)
    return latency


if __name__ == "__main__":
    latency = main()
