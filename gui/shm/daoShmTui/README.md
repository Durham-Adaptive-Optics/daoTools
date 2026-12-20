# daoShmTui

The DAO shared memory viewer in a terminal (Rust, [ratatui](https://ratatui.rs)): over ssh, in
tmux, on a machine without a display.

```
daoShmTui                          # the SHMs of /tmp
daoShmTui -d /tmp -d /dev/shm/loop shIm
daoShmTui --fps 30 --cmap inferno
```

**Read-only by default.** The SHMs go through libdao, with daoBase's Rust client (crate `dao`,
installed by daoBase in `$DAOROOT/rust/dao`), as every DAO program. The list (shape, type,
rate) comes from each file's header (`daoShmInfo`: no SHM opened, no semaphore, no GPU
attach); only the SHM shown is opened (`daoShmOpen`) to read its frames. No semaphore is taken,
nothing is written, a GPU SHM is read through the host copy libdao refreshes. A frame is read when `cnt0` changes, at most `--fps` times a second (20 by default).

**`--write`** allows changes: SHMs (set every element, random values, edit the cursor's value,
load a `.npy`, create an SHM), published through libdao (`daoShmSetData`: cnt0, timestamp,
semaphores, as every writer), which is then loaded at run time; and the tools that start
processes (latency measurements, snapshot loads, DAQ sessions) or write snapshots. Every change
to an SHM asks for a confirmation.

## Build and install

`waf configure build install` (daoTools) builds and installs it when `cargo` and `rustc` >= 1.75
are found (`waf configure --without-rust`: never). A failed cargo build (offline, crates never
fetched) only warns: the rest of daoTools still builds.

**daoBase's Rust client.** The SHMs go through libdao, with daoBase's Rust client (crate
`dao`): daoBase's `waf install` puts it in `$DAOROOT/rust/dao` when it finds cargo and
libclang, and `waf configure` (daoTools) links `gui/shm/daoBase-rust` to it. Its bindgen needs
libclang here too (`apt install libclang-dev`, `dnf install clang-devel`, `brew install llvm`).
By hand, make the link first: `ln -sfn $DAOROOT/rust/dao gui/shm/daoBase-rust`. The binary
finds `$DAOROOT/lib/libdao` at run time by itself (an rpath, `build.rs`).

By hand:

```
ln -sfn $DAOROOT/rust/dao gui/shm/daoBase-rust              # once
cd gui/shm/daoShmTui
cargo build --release --locked                             # target/release/daoShmTui
cargo install --path . --root $DAOROOT --locked            # $DAOROOT/bin/daoShmTui
```

`Cargo.lock` pins the dependency versions that build with Rust 1.75 (ratatui 0.28); keep
`--locked`. Images are drawn in true colour when `COLORTERM` says so, else with the 256-colour
palette (`--256` forces it).

## What it shows

- **The SHMs** of the watched directories, rescanned every second: shape, type, update rate;
  filter (`/`), sort by name, rate or size (`s`).
- **Image**: two pixels per character cell (half blocks), colour maps (viridis, inferno, magma,
  plasma, turbo, gray, hot, coolwarm; reversed), linear / sqrt / log / asinh, range min–max,
  99.9 / 99.5 / 99 %, ±max or locked, rotation and flips, zoom on a cursor, the values drawn in
  the pixels once they are wide enough, colour bar.
- **Vectors**: a line (braille) or bars. **Scalar**: a large number. **Table**: the values, the
  cursor's cell highlighted. **Cubes**: one slice (`[` `]`). **Complex**: |z|, real, imag, phase.
- **Average** of the last N frames, **difference** to a reference frame.
- **Strip**: the trend of the mean, std, min / mean / max, the cursor pixel or the frames
  skipped (Δcnt0); or the histogram of the frame.
- **Status**: cnt0, cnt2, the update rate, frames shown per second, time since the last write,
  min / max / mean / std, the cursor's value.
- **Info** (`i`): every metadata field, the semaphores and the PID and command of the reader
  holding each.
- **Save** (`w`): the frame as `.npy`, in the SHM's own type and shape.
- **Write** (`--write`, or `W` anywhere, which asks first; `W` again: read-only; view): `e` the cursor's value, `V` every element, `R` random values in
  [min, max], `L` a `.npy` file (converted to the SHM's type), `N` a new SHM (name shape type).

The tabs (`1`–`8`), as daoShmViewer's:

| Tab | |
|---|---|
| 1 View | the selected SHM, as above |
| 2 Semaphores | the semaphores of the selected SHM, in columns of 8: free, or the PID and command of the reader holding it |
| 3 Record | N consecutive frames (polled read-only) with their cnt0, cnt2 and timestamps, missed frames counted; saved as `.npy` (frames) or `.npz` (frames, cnt0, cnt2, timestamp) |
| 4 Latency | `daoTimeDiff -S` between two SHMs (`a`, `b`: the list's selection) in its own tmux session, the same session name as daoShmViewer's; AVG / RMS, scatter, histogram; `v` shows its Array SHM |
| 5 Snapshots | `daoSnapshot.py create` / `load` (`--snapshot-dir`, default `$DAODATA/daoSnapshots`) |
| 6 tmux | the sessions and their output (read-only); `Enter` attaches (Ctrl-b d comes back; inside tmux: switch-client) |
| 7 DAQ | daoShmViewer's DAQ tab: root storage, SHM and file sources with their options, YAML export / import, start / finish / recover through `daoDAQCli.py` |
| 8 System | the cores (load bars, isolated ones marked), the real-time or pinned threads busiest first (`t`: real-time / all, `k`: the kernel's too; red: preempted, yellow: sharing their core) and the GPUs, once a second (libdaoSysInfo); `s` saves the reading as JSON (`$DAODATA/daoSysInfo_<host>_<time>.json`, every thread with its note) |

`?` in the viewer lists the keys.

## Code

| File | |
|---|---|
| `src/app.rs` | state, frame processing (average, reference, statistics), keys |
| `src/ui.rs` | drawing |
| `src/tabs.rs` | the tabs, prompts, confirmations, the writes |
| `src/main.rs` | arguments, terminal, event loop, tmux attach |
| `../daoShmCore/src/shm.rs` | SHM files through libdao (daoBase's Rust client): the list and metadata from the headers (daoShmInfo), the newest frame of the SHM shown (opened then; torn reads retried), semaphore users and their commands, `.npy` |
| `../daoShmCore/src/cmap.rs` | colour maps, scales |
| `../daoShmCore/src/tools.rs` | record, latency, snapshots, tmux, DAQ (YAML, daoDAQCli.py), value conversions, `.npy` / `.npz` |
| `../daoShmCore/src/dao.rs` | the writes (`--write`), through libdao |
| `../daoShmCore/src/sysinfo.rs` | libdaoSysInfo (cores, threads, GPUs), loaded at run time for the System tab |

`../daoShmCore` (library `dao_shm`) is the code the three Rust viewers share: daoShmTui,
daoShmViewerGpui and daoShmViewerEgui. It needs Rust >= 1.75, as daoShmTui.
