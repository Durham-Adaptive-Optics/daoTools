Applications
============

daoTools ships a comprehensive set of command-line applications covering centroiding, matrix-vector multiply, pixel calibration, SHM utilities, data conversion, and simulation. All C programs are built by waf and installed to the system prefix; Python scripts are run directly.

Source: ``apps/``

Each real-time loop waits for new data on a semaphore of its own, picked by daoBase: no two readers of an SHM share one, so no number to choose. ``-s <semNb>`` still forces a given semaphore, for older scripts.

.. _apps-part:

Processing during the readout (``-P``)
--------------------------------------

The real-time programs below can work on a frame while it is still being written, packet by packet, instead of waiting
for the whole frame: ``-P <spin_ns>``. The camera writes its frames in parts (``daoShmSetDataPart``) and describes its
packets in the SHM header (``daoShmSetPartLayout``, daoBase); each ``-P`` stage processes a packet as soon as it is there
and publishes its output at the end of the frame.

.. code-block:: bash

    daoPixelCalibrate  -P 50000 -S /tmp/cam.im.shm /tmp/ff.im.shm /tmp/bg.im.shm /tmp/cal.im.shm -L
    daoComputeCentroid -P 50000 -S /tmp/cal.im.shm /tmp/cent.im.shm /tmp/ref.im.shm /tmp/thr.im.shm 8 900 -L
    daoMvM             -P 50000 -S /tmp/cent.im.shm /tmp/CM.im.shm /tmp/modes.im.shm -L

.. list-table::
   :header-rows: 1

   * - Program
     - Per packet
     - At the end of the frame
     - Output packets (a ``-P`` stage after it works by packets too)
   * - ``daoPixelCalibrate``, ``daoPixelExtract``, ``daoPixelSubstractExtract``
     - its pixels
     - publication
     - yes (the input's packets; extracted: their elements)
   * - ``daoPixelCalibratePws``
     - its pixels; the flux added in pixel order
     - publication
     - no (the calibrated pixels are scattered by the mask)
   * - ``daoPixelSubstractExtractNorm(Image)`` (float frames), ``daoCalIntensity(Norm)``, ``daoComputeIntensityPws``
     - its pixels; the sum in pixel order
     - the normalization
     - no
   * - ``daoComputeCentroid``, ``…Relative``, ``…RelativeRef``, ``…Correlation``, ``…CorrelationFFT``,
       ``…Windows``
     - each subaperture (window) whose box, search margin included, is complete
     - publication; the reference update (``-a``)
     - yes, by groups of subapertures (x, y, flux...: one packet each)
   * - ``daoComputeCentroidPws``
     - the quadrant differences of the pupil pixels whose 4 pixels are there
     - the slopes, with the flux
     - no
   * - ``daoDescrambleOcam2``
     - each output pixel whose raw sample is there
     - publication
     - no (scattered)
   * - ``daoMvM``
     - ``y += M[:, packet] x[packet]``
     - publication
     - no
   * - ``daoCpuPipeline -P``
     - its first stages that can (see :doc:`cpu_pipeline`)
     - the other stages
     -
   * - ``daoGpuPipeline -P``
     - the packet copied to the GPU (see :doc:`gpu_pipeline`)
     - the whole graph
     -

- The results are those without ``-P``: bit for bit, as both run the same code on the same elements in the same order
  (the sums are made in pixel order whatever the order the packets arrive in); only the MVM (and what follows it) differs
  by the order of its sums, by column blocks.
- Packets are taken in the order they arrive. ``spin_ns``: ``0`` sleeps while waiting (futex, a few us to wake up, no
  CPU), ``-1`` spins (lowest latency, one core), ``N`` spins up to ``N`` ns then sleeps.
- Without ``-P``, nothing changes. With ``-P`` and an input without a packet table, the stage reads whole frames and
  switches to packets once the input has a table (the stage before it may start later), and back if it is removed; its
  log (``-d 1``) says when it works packet by packet.
- The outputs are published as whole frames too (counters, semaphores, ``cnt2`` = the frame number), so a reader of whole
  frames (viewer, DAQ, a stage without ``-P``) sees no difference. A frame a stage was too late for (``DAO_OVERWRITE``)
  is not published; the status line counts them (``lost=``).

Measured on a 240 x 240 Shack-Hartmann frame (30 x 30 subapertures, 30 packets of 8 lines, 500 modes, no RT priority),
from the last camera packet to the MVM output (``daoPixelCalibrate``, ``daoComputeCentroid``, ``daoMvM``): 327 us by whole
frames, 27 us with ``-P 0``, 16 us with ``-P -1`` (median).


Wavefront Sensing & Centroiding
--------------------------------

daoComputeCentroid
~~~~~~~~~~~~~~~~~~

Core Shack-Hartmann centroid computation. Reads frames from an input SHM, computes centre-of-mass slopes for each sub-aperture, and writes the result to an output SHM.

.. code-block:: bash

    daoComputeCentroid -S <in_shm> <centroid_shm> <ref_shm> <threshold_shm> <subaSize> <nbSuba> \
                       [-s <semNb>] [-f <minFlux_shm>] [-P <spin_ns>] -L

``-P <spin_ns>``: each subaperture as soon as its pixels are there (see `Processing during the readout (-P)`_).

Variants:

- ``daoComputeCentroidPws`` — Pyramid WFS centroiding
- ``daoComputeCentroidRelative`` — Relative (differential) centroiding
- ``daoComputeCentroids.py`` — Python reference implementation
- ``daoComputeCentroidsSlow.py`` — Slow (debug) Python centroider
- ``daoComputeIntensityPws.c`` — Pyramid WFS intensity measurement

daoComputeCentroidCorrelation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Cross-correlates each sub-aperture spot against a reference template (instead of a centre-of-gravity). The reference SHM holds one ``subaSize``x``subaSize`` template per sub-aperture, stacked row-wise; the correlation peak is found by an integer-pixel windowed shift search out to ``searchRange``.

.. code-block:: bash

    daoComputeCentroidCorrelation -S <in> <centroid> <subApCentres> <refImage> <threshold> \
                                   <subaSize> <nbSuba> <searchRange> [-s <semNb>] [-a <alpha>] -L

``-a <alpha>`` enables an optional running-average (EMA) update of the reference: after each frame's centroids are published, the just-observed spot (re-aligned by that frame's own centroid) is blended into the reference at rate ``alpha`` in ``(0, 1]``, so the reference tracks slow drift instead of staying fixed at its initial calibration. Runs strictly after the centroid SHM is published, off the real-time critical path. Disabled (``alpha=0``) by default.

daoComputeCentroidCorrelationFFT
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Same correlation-centroiding idea, but computes the full periodic correlation surface for each sub-aperture via FFT instead of a windowed shift search — the whole box is searched for the price of one FFT round trip, so no ``searchRange`` argument is needed. Precision (float32 vs float64) is auto-detected from the input image SHM's ``atype``; all 5 SHMs must share that atype. Requires FFTW (see the top-level README) — built only when available.

.. code-block:: bash

    daoComputeCentroidCorrelationFFT -S <in> <centroid> <subApCentres> <refImage> <threshold> \
                                      <subaSize> <nbSuba> [-s <semNb>] [-a <alpha>] -L

Same ``-a <alpha>`` running-average reference update as ``daoComputeCentroidCorrelation``.

daoPrepCentroidLut.py
~~~~~~~~~~~~~~~~~~~~~

Generates the sub-aperture look-up table (LUT) and reference SHMs required by the centroid processes:

.. code-block:: bash

    daoPrepCentroidLut.py --config system.yaml

daoPrepPwfs.py
~~~~~~~~~~~~~~

Prepares reference data structures for pyramid WFS operation.


Matrix-Vector Multiply (MVM)
-----------------------------

daoMvM
~~~~~~

High-performance matrix-vector multiply reconstructor. Multiplies the control matrix by the incoming slope vector and writes DM commands.

.. code-block:: bash

    daoMvM -S <input_shm> <matrix_shm> <output_shm> [-s <semNb>] [-C <cpu>] [-N <blasThreads>] [-P <spin_ns>] -L

``-P <spin_ns>``: ``y`` accumulated on the input's packets as they come (see `Processing during the readout (-P)`_).

- ``daoMvM.py`` — Python reference implementation (slower, for debugging)
- ``daoMvMGPU.c`` — GPU-accelerated MVM via CUDA (requires CUDA build). GPU SHMs
  (daoBase ``daoShmCreateGpu``) are used in place, with no host copy; the loop
  then runs on their GPU.

To run several steps on the GPU as one process (calibration, centroiding, MVM,
gain...), see :doc:`gpu_pipeline`.


Pixel Calibration
-----------------

daoPixelCalibrate
~~~~~~~~~~~~~~~~~

Applies flat-field and background correction to a raw camera stream:

.. code-block:: bash

    daoPixelCalibrate -S <raw_shm> <flat_shm> <background_shm> <output_shm> [-s <semNb>] [-C <cpu>] [-P <spin_ns>] -L

``-P <spin_ns>`` calibrates each packet as soon as it is written (see `Processing during the readout (-P)`_). ``-C <cpu>`` pins the real-time thread to a CPU core. The loop also locks memory (``mlockall``), pre-warms the calibration buffers before entering the loop, and throttles its telemetry print to once every 2000 frames — all to keep page-fault and I/O jitter off the real-time path.

- ``daoPixelCalibratePws.c`` — Pyramid WFS variant with additional corrections

daoTakeBg.py
~~~~~~~~~~~~

Records background frames and writes the mean to a SHM file:

.. code-block:: bash

    daoTakeBg.py <camera_shm> <background_shm> --nframes 200


SHM Utilities
-------------

daoShmMonitoring
~~~~~~~~~~~~~~~~

Monitors a SHM stream and prints per-frame statistics (mean, min, max, count) to the terminal:

.. code-block:: bash

    daoShmMonitoring <shm_file>

- ``daoShmMonitoring1Value.c`` — Single-scalar SHM monitor

daoShm2Fits
~~~~~~~~~~~

Records ``N`` frames from a SHM stream and saves them to a FITS file:

.. code-block:: bash

    daoShm2Fits <shm_file> <output.fits> <N_frames>

daoFits2Shm.py
~~~~~~~~~~~~~~

Writes a FITS file (or cube) into a SHM stream, one frame at a time:

.. code-block:: bash

    daoFits2Shm.py <input.fits> <shm_file>

daoSnapshot.py
~~~~~~~~~~~~~~

Captures a single frame from a SHM and saves it to FITS or NumPy:

.. code-block:: bash

    daoSnapshot.py <shm_file> <output.fits>

daoShmRate.py
~~~~~~~~~~~~~

Measures and prints the update rate of a SHM stream:

.. code-block:: bash

    daoShmRate.py <shm_file>

daoShmSlice
~~~~~~~~~~~

Each time the input SHM is published, copies a range of its values into the
output SHM (from its first value) and publishes it, with the input's ``cnt2``.
Both SHMs have the same data type; the input may be a GPU SHM (its host copy is
read).

.. code-block:: bash

    daoShmSlice -S <in_shm> <out_shm> [-o <offset>] [-n <count>] [-s <semNb>] -L

``-o`` is the first input value copied (default 0), ``-n`` the number of values
(default: the size of the output SHM). For example, the first half of a
centroid vector (the slopes) as a separate measurement vector:
``daoShmSlice -S centroids.im.shm slopes.im.shm -s 2 -L``.

SHM Arithmetic
~~~~~~~~~~~~~~

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Tool
     - Description

   * - ``daoShmAdd``
     - Adds two SHM streams element-wise and writes to an output SHM.

   * - ``daoShmCombiner``
     - Combines multiple SHM channels by summing into one output.

   * - ``daoShmConcatenate``
     - Concatenates two SHM arrays along the first axis.

   * - ``daoShmConcatenateFine``
     - Fine-grained concatenation with configurable stride.

   * - ``daoAvgShm``
     - Running average of SHM frames.

   * - ``daoAvgDoubleShm``
     - Running average for double-precision SHM.

   * - ``daoStatShm``
     - Per-pixel statistics (mean, variance) over a SHM stream.

   * - ``daoDownsample``
     - Spatial downsampling of a 2-D SHM frame.

   * - ``daoPixelExtract``
     - Extracts a sub-region from a SHM frame.

   * - ``daoApplyGain``
     - Multiplies a SHM stream by a scalar gain SHM.


Loop & Filter Utilities
-----------------------

daoLeakyIntegrator
~~~~~~~~~~~~~~~~~~

Standalone leaky integrator: accumulates an input SHM stream with configurable gain and leak:

.. code-block:: bash

    daoLeakyIntegrator -v <input_shm> -o <output_shm> \
                       -g <gain_shm> -l <leak_shm>

- ``daoLeakyIntegratorMap.c`` — Per-actuator gain/leak map variant

OMGI: daoPseudoOpenLoop and daoModalGainOptimizer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The optimized modal gain integrator: ``daoLeakyIntegrator -m`` (one gain per mode), its
gains fitted while the loop runs. ``daoPseudoOpenLoop`` rebuilds, every frame, what the
sensor would see with the DM flat, ``pol(t) = residual(t) - command(t - delay)``;
``daoModalGainOptimizer`` replays, on batches of it, an integrator with the loop delay for
every mode and every gain tried, and writes the best gain of each mode to the integrator's
gain SHM. The fit does not depend on the gains the data was taken with; the loop delay
(``-k``) must be the real one.

.. code-block:: bash

    daoLeakyIntegrator -S <modes> <offset> <command> <loopCmd> <gain> <leak> -m -P -L
    daoPseudoOpenLoop -S <modes> <command> <pol> -k <delay> -L
    daoModalGainOptimizer -S <pol> <gain> -k <delay> [-n 1000] [-K <leak>] -L

When the per-mode gains are applied before a scalar integrator (``daoApplyGain -m`` then
``daoLeakyIntegrator``), write them to ``daoApplyGain``'s gain SHM and pass the scalar
gain with ``-G``: the gains written are divided by it. ``build/tests/testModalGain`` checks
both against a closed loop.

daoFastAndFurious.py
~~~~~~~~~~~~~~~~~~~~

Fast & Furious focal-plane wavefront sensing (Keller 2012, Korkiakoski 2014, Bos 2020):
sequential phase diversity on a non-coronagraphic PSF, the diversity being F&F's own last
correction. The odd part of the pupil phase comes from the odd part of the image, the even
part's magnitude from its even part and its sign from the previous image. Modal: the phase
is solved on the M2A modes, through a reconstructor from the focal-plane fields of the
modes, computed once (``daoFastAndFuriousLib.py``).

The correction ``theta`` is written as an offset on the output SHM, ``out = out0 + T theta``,
``T`` picked from the SHM's size: a modal channel (identity), a DM actuator channel
(``-z`` M2A) or a WFS reference (``-I`` modal interaction matrix: F&F with the AO loop
closed, which then puts the correction on the DM).

.. code-block:: bash

    # the pupil phase of the M2A modes: Gaussian influence functions on the DM map
    daoFastAndFurious.py basis ffBasis.npz -m <dmMap> -z <M2A> -M 50 [-D <pupil in pitches>]
    # PSF centre, camera orientation (8 transposes/flips), basis sign and scale, from pokes
    daoFastAndFurious.py calibrate ffCalib.npz -i <camera> -o <output> -B ffBasis.npz \
                         -q <px per lambda/D> -N 63 -a <poke> [-f]
    # the loop
    daoFastAndFurious.py run -i <camera> -o <output> -B ffBasis.npz -C ffCalib.npz \
                         -N 63 -g 0.3 -l 0.97 [-n <frames>] [-d <skip>] [-e <enable>]

A basis file is an npz with ``pupil`` (nPup x nPup), ``basis`` (nModes x nPup x nPup, rad
per unit command) and optionally ``pupDiam``: an exact basis (a numerical twin's) can
replace the Gaussian one. ``daoFastAndFurious.py sim`` is a simulated camera reading a
modal command SHM, for end-to-end checks. Requirements: unsaturated PSF, sampled at
FWHM >= 2 pixels (``-q`` >= 2), narrow band, phase below ~1 rad rms, a centrosymmetric
pupil (its symmetric part is used). ``tests/test_daoFastAndFurious.py`` checks the
calibration and the loop's convergence on the simulator.

daoEtfMeasure.py
~~~~~~~~~~~~~~~~

The error transfer function (ETF) of the loop on one mode. A random disturbance, the mode's
M2A column times ``amplitude x U(-1, 1)`` each frame, is written to a DM channel in step with
the WFS modes, first with the loop closed, then open; ``ETF = CSD(closed, open) / PSD(open)``.
The loop is left **open**; the disturbance channel is zeroed at the end, on Ctrl-C / SIGTERM
and on an error.

.. code-block:: bash

    daoEtfMeasure.py <mode> <amplitude> --fs <Hz> | --fs-shm <frame rate SHM> [-t 30] \
        --loop <lpCmd> --gain <lpGain> --modes <WFS modes> --dist <DM channel> --m2a <M2A> \
        [--start 50 --end 15000 -N 6] [--telemetry <folder>] [--no-plot] [--no-save]

The data (``data_rtf``: the modes closed and open, the disturbance, ``fs``, ``mode``, the
gain, the SHMs) is saved as ``<telemetry>/<YYYY_MM_DD>/<tn>/<tn>_data_rtf.npy`` and
``<telemetry>/tmp/current_telemetry_folder.txt`` points at it, for ``daoEtfDisp``. The model,
the ETF computation and the files are in ``daoEtfLib.py``.


daoClock
~~~~~~~~

High-resolution software clock: ticks a SHM counter at a target frequency:

.. code-block:: bash

    daoClock <clock_shm> <freq_shm>

daoHighPassFilter
~~~~~~~~~~~~~~~~~

Temporal high-pass filter applied per-pixel to a SHM stream.

daoModesCutoff / daoModesCutoffFull
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Modal cutoff filters: zeroes out higher-order modes in the control matrix output.

daoCommandFilter
~~~~~~~~~~~~~~~~

Filters the DM command SHM through a user-supplied transfer function.


Timing & Latency
----------------

daoTimeDiff
~~~~~~~~~~~

Measures the latency between two SHM timestamps and now computes the running average and RMS automatically over a sliding window of ``popSize`` samples:

.. code-block:: bash

    daoTimeDiff -S <SHM1> <SHM2> <measurement_shm> [-n <popSize>] [-m] -L

- waits on a semaphore of its own, so it never takes frames from the pipeline's readers (semaphore numbers after the two SHMs, from older command lines, are ignored with a warning)
- ``-n <popSize>`` — sliding-window size for the AVG/RMS computation (default 100)
- ``-m`` — verbose mode: also print each pair's frame IDs and raw diff (off by default; without it the print is a fixed-width, ~1 Hz-throttled line so per-iteration ``fflush`` stays off the critical path)
- Publishes ``<measurement>Avg`` and ``<measurement>Rms`` scalar SHMs plus a ``<measurement>Array`` SHM holding the sliding window in chronological order, for GUIs (e.g. ``daoShmViewer``'s "SHM Latency" tab) to plot directly without re-measuring anything themselves.

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Tool
     - Description

   * - ``daoTimeDiffNCurse``
     - ``ncurses`` live display of SHM latency.

   * - ``daoTimeDiffStat``
     - Statistical summary (min/max/mean/std) of SHM latency over N frames. Kept as a separate tool for other uses now that ``daoTimeDiff`` computes AVG/RMS itself.

   * - ``daoSetLatency``
     - Injects a fixed artificial latency into a SHM stream for testing.

   * - ``daoPlotLatency.py``
     - Python script to plot recorded latency data.


Data Conversion & I/O
----------------------

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Tool
     - Description

   * - ``daoNpy2Shm.py``
     - Write a NumPy ``.npy`` file into a SHM stream.

   * - ``daoTakeDataCubeFITS.py``
     - Record an ROI from N frames from a SHM stream to a FITS cube. Usage is
       ``<shm> <nFrames> <description> <width> <cx> <cy>``. The output is
       written below ``$DAODATA/data`` and includes ``FPS``, ``DIT``,
       ``Nframes``, ``ROI``, ``CX``, and ``CY`` FITS header values.

   * - ``daoTakeDataCubeNPY.py``
     - Record an ROI from N frames to a NumPy ``.npy`` file. Usage is
       ``<shm> <nFrames> <description> <width> <cx> <cy>``; output is written
       below ``$DAODATA/data``.

   * - ``daoDescrambleOcam2``
     - Reorder pixels from OCAM2k's scrambled readout format.

   * - ``daoDMSend``
     - Send a static DM command from a file to the DM SHM.

   * - ``daoRandImageU16Write``
     - Fill a SHM with random ``uint16`` data (for testing).

   * - ``daoRandWriter / daoRandWriterSync``
     - Continuous random data writers (free-running / sync'd to clock).


Simulation
----------

daoReconstructor.py
~~~~~~~~~~~~~~~~~~~

Minimal Python MVM reconstructor script for debugging and offline testing. Reads an input SHM, multiplies by a reconstruction matrix SHM, and writes to an output SHM:

.. code-block:: bash

    daoReconstructor.py -i <input_shm> -r <recon_shm> -o <output_shm>

Runs at reduced scheduling priority (``nice +10``). Intended as a reference implementation — for production use the C ``daoMvM`` binary.

daoTurbulenceSimulator.py
~~~~~~~~~~~~~~~~~~~~~~~~~

Simulates Kolmogorov atmospheric turbulence and streams phase screens into a SHM for closed-loop testing without a real atmosphere:

.. code-block:: bash

    daoTurbulenceSimulator.py --r0 0.15 --L0 25 --shm /tmp/turb.im.shm

daoPwfsSimulator.py
~~~~~~~~~~~~~~~~~~~

Simulates pyramid WFS signals from an incoming phase screen SHM.

daoNoisyPsfGenerator.py
~~~~~~~~~~~~~~~~~~~~~~~~

Generates a simulated noisy PSF and writes it to a SHM.


Logging & Communication
-----------------------

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Tool
     - Description

   * - ``daoRecvLogs.py``
     - ZMQ subscriber that collects and displays DAO log messages.

   * - ``daoSendLogs.py``
     - Forwards log messages from a file to the ZMQ log broker.

   * - ``daoLogToScreen.py``
     - Pretty-prints live DAO logs to the terminal.

   * - ``daoProxyLog.py``
     - ZMQ log proxy / relay between publishers and subscribers.

   * - ``daoSendCommand.py``
     - CLI wrapper to send a ``daoCommand`` protobuf message to any process.

   * - ``daoStrCmd.py / daoReadStr.py / daoWriteStr.py``
     - String-based SHM command helpers.

   * - ``daoRemoteShmFileServer.py``
     - ZMQ server that exposes local SHM files to ``daoRemoteShmFileClient`` over TCP.

   * - ``daoRedisCheck.py``
     - Checks connectivity and health of the Redis telemetry database.

   * - ``daoDAQCli.py``
     - CLI interface to :doc:`daoDAQ` — upload config, start/stop sessions, query state.


Real-Time Display (RTD)
-----------------------

Lightweight Python RTD scripts that render SHM data to the terminal or a minimal window at high frame rate:

.. list-table::
   :widths: 30 70
   :header-rows: 1

   * - Script
     - Description

   * - ``daoImageRTD.py``
     - Display a 2-D image SHM as a false-colour terminal plot.

   * - ``daoImageRTDFloat.py``
     - Float-precision variant of ``daoImageRTD``.

   * - ``daoBarRTD.py``
     - Bar-chart display of a 1-D SHM vector.

   * - ``daoShRTD.py``
     - Shack-Hartmann slope display.

   * - ``daoWavefrontRTD.py``
     - Reconstructed wavefront RTD.

   * - ``daoPlotRTD.py``
     - General-purpose line-plot RTD for scalar SHM streams.


Project Scaffolding
-------------------

daoNewPipeline.py
~~~~~~~~~~~~~~~~~

Generates a complete AO real-time pipeline project (pyramid or Shack-Hartmann
WFS) from a short YAML description of the WFS and the DM, and optionally its
OOPAO numerical twin. The project is made of generic daoTools programs only, so
it builds, installs and runs at once, in simulation:

.. code-block:: bash

    daoNewPipeline.py --example shack_hartmann > myAos.yaml   # or --example pyramid
    daoNewPipeline.py myAos.yaml -o ~/dev/myAos                # the pipeline and its twin (twin/)
    cd ~/dev/myAos && waf configure --prefix=$DAOROOT && waf install
    myAosStart                 # the pipeline, fed by the twin (--random: random frames, --sim: a camera)
    myAos                      # the launchpad: everything from buttons

The twin plays the bench in simulation: it reads the pipeline's DM command and
writes the WFS frame and a science image, one step per command (one frame of delay,
as a bench); its turbulence is controlled while it runs:

.. code-block:: text

      myAosTwinCtrl.py / myAosTwinSetAtm.py
                 |  TwinAtmEnable, TwinAtmR0, TwinAtmWind, TwinAtmSeed
                 v
    +---------------- twin (OOPAO, tmux myAosTwin) ----------------+
    |  atmosphere -> telescope -> DM -+-> WFS ----------------------+-- WfsRaw --> pipeline (myAosStart):
    |                       ^         +-> science camera -----------+-- SciImg --> GUIs     WFS front -> I2M
    +-----------------------|---------------------------------------+               -> integrator -> M2A
                            |                                                       -> DM channels combiner
                            +----------------------------- DmCmd <--------------------------------+

Options: ``-o`` the output folder (its name is the project name), ``--name``,
``--no-twin`` (without the twin, by default in ``<output>/twin``), ``--install-oopao
pypi|github``, ``--no-install``, ``--git-init``,
``--example pyramid|shack_hartmann``.

The twin runs on OOPAO, installed apart. The generator checks that
``python3`` can import it; if not, it prints the install commands
(``python3 -m pip install oopao``, or from ``git+https://github.com/cheritier/OOPAO.git``)
and, in a terminal, asks whether to run one; ``--install-oopao`` installs without
asking, ``--no-install`` never offers. Nothing is installed silently.

The chains, as ``daoTools`` programs when run one process per stage:

- pyramid: ``daoCalIntensityNorm`` -> ``daoMvM`` (I2M) -> ``daoLeakyIntegrator``
  (on the modes) -> ``daoMvM`` (M2A) -> ``daoShmCombiner`` (loop, pokes, flat,
  disturbance);
- Shack-Hartmann: ``daoPixelCalibrate`` -> ``daoComputeCentroidRelativeRef`` ->
  ``daoMvM`` (I2M) -> ``daoLeakyIntegrator`` -> ``daoMvM`` (M2A) -> ``daoShmCombiner``.

``<name>PipelineConfig.py`` describes the chain once; ``<name>Start`` runs it by
default as one ``daoCpuPipeline`` process (the whole chain, the combiner as its
``combine`` stage), or one process per stage (``--separate``, each MVM on the CPU
or a GPU with ``--i2m-device gpu:N``), or with ``daoGpuPipeline``
(``--gpu-pipeline N``: one CUDA graph per frame; ``--gpu-shm N``: one process per
stage), each real-time process pinned to a CPU of its own (``daoRtPin``). The
project comes with calibration scripts (background, reference, valid pixels or
sub-apertures, interaction matrix, flat), PyQt GUIs built on ``daoAoWidgets`` and
``daoAoCtrl.ui``, and ``daoToolsLib`` for the calibration maths. The templates
are ``templates/common`` plus, over it, ``templates/pyramid`` or
``templates/shack_hartmann`` (what is specific to the WFS).

``waf install`` puts the templates in ``$DAOROOT/share/daoTools/templates``;
``templates/README.md`` and each template's README document every script and
option of a generated project.
