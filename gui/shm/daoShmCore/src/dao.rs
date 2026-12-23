//! Writes, through libdao (the daoBase Rust client, crate `dao`): daoShmSetData publishes a
//! frame as every writer does (cnt0, timestamp, semaphores); daoShmCreate makes a new SHM.

use std::path::Path;

use daobase::{DataType, Shm};

pub struct Dao;

impl Dao {
    /// The writer (always available: libdao is linked).
    pub fn load() -> Result<Dao, String> {
        Ok(Dao)
    }

    /// Writes a whole frame (raw bytes in the SHM's type, nelement values) as a new frame.
    pub fn write(&self, path: &Path, raw: &[u8], nelement: usize) -> Result<(), String> {
        let mut shm = Shm::open(&path.to_string_lossy()).map_err(|e| format!("daoShmOpen({}) failed ({})", path.display(), e))?;
        if shm.nelement() != nelement {
            return Err(format!("{}: {} values, not {}", path.display(), shm.nelement(), nelement));
        }
        shm.set_bytes(raw).map_err(|e| format!("daoShmSetData({}) failed ({})", path.display(), e))
    }

    /// Creates (or recreates) an SHM: naxis sizes, dao atype; zero-filled.
    pub fn create(&self, path: &Path, size: &[u32], atype: u8) -> Result<(), String> {
        let dtype = DataType::from_code(atype).ok_or_else(|| format!("atype {}: not a dao type", atype))?;
        Shm::create_with_type(&path.to_string_lossy(), size, dtype)
            .map(drop)
            .map_err(|e| format!("daoShmCreate({}) failed ({})", path.display(), e))
    }
}
