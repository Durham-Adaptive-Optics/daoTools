# daoShmViewerEgui

The DAO shared memory viewer on [egui](https://www.egui.rs) (eframe, drawn with OpenGL):
the same viewer as [daoShmViewerGpui](../daoShmViewerGpui/README.md), on a lighter toolkit.

```
daoShmViewerEgui [-d DIR]... [--size WxH] [--fps N] [--write] [--snapshot-dir D] [--light] [NAME]
```

daoShmTui's features, with the mouse and buttons instead of keys:

- **list** (left): the SHMs of the directories (`-d`, default `/tmp`), rescanned every
  second, one line each with their shape and update rate; a filter (every word must be in
  the path) and a sort (name, rate, size);
- **view**: the selected SHM live (at most `--fps` frames a second, only when cnt0
  changes): an image, a line, bars, a table or a value (`view: auto` picks an image for a
  2-D SHM, a line for a vector, a large number for a scalar); colour maps (viridis, inferno,
  magma, plasma, turbo, gray, hot, coolwarm) and their direction; scales (linear, sqrt,
  log, asinh); ranges (min-max, 99.9 / 99.5 / 99 %, ±max) and a locked range; rotation and
  flips; the average of the last 4, 16 or 64 frames; a reference frame subtracted; a
  strip with a trend (mean, std, min / mean / max, the picked pixel, frames per update) or
  a histogram; cube slices and complex parts; pause; the frame saved as `.npy`;
- **image**: wheel to zoom around the mouse, drag to pan, double-click to fit, click to
  pick a pixel; the value under the mouse in the status line; a **line cut** (drag from
  one end to the other: the values along it plotted below) and **x/y cuts** (the row and
  column profiles beside the image, through the pixel under the mouse, else the picked one);
- **tabs**: metadata; semaphores and who waits on them; quick record of N frames (`.npy`,
  or `.npz` with cnt0, cnt2, timestamps); SHM-to-SHM latency (`daoTimeDiff` in tmux);
  snapshots (`daoSnapshot.py`); tmux sessions and their output; DAQ sessions
  (`daoDAQCli.py`); system (cores, real-time and pinned threads, GPUs: libdaoSysInfo);
  writes; help.

Read-only by default: nothing is written, no semaphore is taken (the SHMs are read through
libdao, daoBase's Rust client). `--write`, or the "write" box (toolbar, or "allow writes" in the Write tab) while it runs:
set every element, random values, edit a value (double-click its cell in the table view, type,
Enter; or the picked pixel in the Write tab), load a `.npy`, create an SHM
(through libdao), start and stop latency measurements, create and load
snapshots, run DAQ sessions; every change but the edit of the picked pixel asks first.

The SHM reading, colour maps and tools are the crate the Rust viewers share
(`../daoShmCore`: `shm.rs`, `cmap.rs`, `tools.rs`, `dao.rs`, `sysinfo.rs`): the viewers stay the same.

## Compared with daoShmViewerGpui

- **Build**: no system development package but libclang (daoBase's Rust client, see
  daoShmTui's README). The binary links libc and libdao: X11, Wayland, OpenGL and xkbcommon
  are loaded when it starts. The first build takes a minute or two.
- **Run**: OpenGL 2.0 (or ES 2.0), not Vulkan; a software renderer will do (Mesa llvmpipe,
  e.g. in Xvfb).
- **Same Rust**: egui 0.38 needs a recent Rust too: the rustup toolchain of
  `rust-toolchain.toml` (1.100.1, the one of daoShmViewerGpui). The system Rust is left
  alone; daoShmTui still builds with Rust 1.75.

## Build

`waf configure` (daoTools) builds and installs it when rustup has the toolchain, and says
what is missing otherwise (`waf configure --without-egui`: never). Without rustup:

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --no-modify-path --profile minimal --default-toolchain none
~/.cargo/bin/rustup toolchain install 1.100.1 --profile minimal
```

(daoTools' `install.sh --gpui` does both.) On macOS the same, with the Xcode Command Line
Tools (`xcode-select --install`) and no other package; it draws with OpenGL, which macOS
still provides. By hand, in this folder:
`cargo build --release --locked` (rustup picks the toolchain of `rust-toolchain.toml`), the
binary in `target/release/daoShmViewerEgui`.

`Cargo.lock` pins the versions that build with that toolchain; `cargo update` only on
purpose, then check that it still builds.
