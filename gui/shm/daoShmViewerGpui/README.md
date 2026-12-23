# daoShmViewerGpui

The DAO shared memory viewer on [GPUI](https://www.gpui.rs) (Zed's GPU UI framework),
with the [gpui-kit](https://gpui-kit.com) components: a native window drawn by the GPU.

```
daoShmViewerGpui [-d DIR]... [--write] [--snapshot-dir D] [--light] [NAME]
```

daoShmTui's features, with the mouse and buttons instead of keys:

- **list** (left): the SHMs of the directories (`-d`, default `/tmp`), rescanned every
  second, one line each with their shape and update rate; a filter (every word must be in
  the path) and a sort (name, rate, size);
- **view**: the selected SHM live (at most `≤ fps` frames a second, only when cnt0
  changes): an image, a line, bars, a table or a value (`view: auto` picks an image for a
  2-D SHM, a line for a vector, a large number for a scalar); colour maps (viridis, inferno,
  magma, plasma, turbo, gray, hot, coolwarm) and their direction; scales (linear, sqrt,
  log, asinh); ranges (min-max, 99.9 / 99.5 / 99 %, ±max) and a locked range; rotation and
  flips; the average of the last 4, 16 or 64 frames; a reference frame subtracted; a
  strip with a trend (mean, std, min / mean / max, the picked pixel, frames per update) or
  a histogram; cube slices and complex parts; pause; the frame saved as `.npy`;
- **image**: wheel to zoom around the mouse, drag to pan, double-click to fit, click to
  pick a pixel; the value under the mouse in the status line (min, max, mean, std, range,
  displayed frames per second, non-finite values); a **line cut** (drag from one end to
  the other: the segment on the image, the values along it plotted below, with its ends
  in SHM coordinates, length, min, max, mean); **x/y cuts** (the row profile below the
  image and the column profile on its right, aligned with it whatever the zoom, through
  the pixel under the mouse, else the picked one);
- **tabs**: metadata; semaphores and who waits on them; quick record of N frames (`.npy`,
  or `.npz` with cnt0, cnt2, timestamps); SHM-to-SHM latency (`daoTimeDiff` in tmux,
  start A and end B from the list, its values plotted); snapshots (`daoSnapshot.py`); tmux
  sessions and their output (open one in a terminal); DAQ sessions (`daoDAQCli.py`:
  sources, their fields, root, import / export, start / finish, recover); system (cores,
  real-time and pinned threads, GPUs: libdaoSysInfo); writes; help.

Read-only by default, as daoShmTui: nothing is written, no semaphore is taken (the SHMs are
read through libdao, daoBase's Rust client). `--write`, or the "write" box (toolbar, or "allow writes" in the Write
tab) while it runs: set every element, random values, edit a value (double-click its cell in
the table view, type, Enter; or the picked pixel in the Write tab),
load a `.npy`, create an SHM (through libdao), start and stop latency
measurements, create and load snapshots, run DAQ sessions; every change but the edit of
the picked pixel asks first. `NAME` selects an SHM (its name, else the first path containing it);
`--light` for a light theme.

The SHM reading, colour maps and tools are the crate the Rust viewers share
(`../daoShmCore`: `shm.rs`, `cmap.rs`, `tools.rs`, `dao.rs`, `sysinfo.rs`): the viewers stay the same.

## Build

GPUI needs a recent Rust and a few system libraries, so the build is optional:
`waf configure` (daoTools) builds and installs it when it finds them, and says what is
missing otherwise (`waf configure --without-gpui`: never). The first build fetches and
compiles GPUI: several minutes and a few GB in `build/cargo-gpui`.

The SHMs go through libdao, with daoBase's Rust client (`$DAOROOT/rust/dao`, linked as
`gui/shm/daoBase-rust` by `waf configure`); its bindgen needs libclang. See daoShmTui's README.

- **Rust >= 1.100 through [rustup](https://rustup.rs)**, the toolchain of
  `rust-toolchain.toml` (gpui-kit 0.13 needs it). The system Rust is left alone: daoShmTui
  still builds with Rust 1.75. Without rustup:

  ```bash
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --no-modify-path --profile minimal --default-toolchain none
  ~/.cargo/bin/rustup toolchain install 1.100.1 --profile minimal
  ```

  (`--no-modify-path`: `~/.cargo/bin` stays off the PATH, `waf configure` finds rustup
  there.) daoTools' `install.sh --gpui` does both.
- **System libraries** (Debian / Ubuntu names):

  ```bash
  sudo apt install libxkbcommon-dev libxkbcommon-x11-dev libx11-xcb-dev libxcb1-dev \
      libwayland-dev libfontconfig-dev libfreetype-dev libvulkan1
  ```

- **macOS**: the same rustup toolchain, no package (Cocoa, Metal, Core Text). The Metal
  shaders are compiled at build time by Xcode's `metal` compiler, which the Command Line
  Tools do not have: install Xcode (App Store), then

  ```bash
  sudo xcode-select -s /Applications/Xcode.app
  xcodebuild -downloadComponent MetalToolchain        # Xcode >= 26
  ```

- **To run**: on Linux, an X11 or Wayland session with a working Vulkan driver (a GPU, or
  `mesa-vulkan-drivers` for software rendering). Over `ssh -X` GPUI generally cannot draw;
  run it on the machine's own session.

By hand, in this folder: `cargo build --release --locked` (rustup picks the toolchain of
`rust-toolchain.toml`), the binary in `target/release/daoShmViewerGpui`.

`Cargo.lock` pins the versions that build with that toolchain; `cargo update` only on
purpose, then check that it still builds.
