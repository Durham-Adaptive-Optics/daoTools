//! The DAO shared memories for the Rust viewers (daoShmTui, daoShmViewerGpui,
//! daoShmViewerEgui): one copy of the code they share.
//!
//! - `shm`: the SHM files, read-only (header, frames, counters, semaphores);
//! - `cmap`: colour maps and scales;
//! - `dao`: the writes, through libdao (loaded at run time);
//! - `tools`: quick record, latency, snapshots, tmux, DAQ;
//! - `sysinfo`: the cores, threads and GPUs (libdaoSysInfo, loaded at run time).

pub mod cmap;
pub mod dao;
pub mod shm;
pub mod sysinfo;
pub mod tools;
