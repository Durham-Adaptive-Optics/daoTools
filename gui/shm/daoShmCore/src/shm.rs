//! DAO SHM files, through libdao (the daoBase Rust client, crate `dao`). The list, the
//! metadata and the update rates come from each file's header (daoShmInfo: no SHM opened, no
//! semaphore, no GPU attach); an SHM is opened (daoShmOpen) only to read its frames or its
//! semaphores' readers, e.g. the one shown. A GPU SHM is read through the host copy libdao
//! refreshes.

use std::cell::{RefCell, RefMut};
use std::path::{Path, PathBuf};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use daobase::Shm;

/// DAO_GPU_MIRROR (dao.h): the writer keeps the host copy of a GPU SHM current
const DAO_GPU_MIRROR: u32 = 0x1;

/// dao atype
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum DType {
    U8,
    I8,
    U16,
    I16,
    U32,
    I32,
    U64,
    I64,
    F32,
    F64,
    C64,
    C128,
}

impl DType {
    fn from_atype(a: u8) -> Option<DType> {
        Some(match a {
            1 => DType::U8,
            2 => DType::I8,
            3 => DType::U16,
            4 => DType::I16,
            5 => DType::U32,
            6 => DType::I32,
            7 => DType::U64,
            8 => DType::I64,
            9 => DType::F32,
            10 => DType::F64,
            11 => DType::C64,
            12 => DType::C128,
            _ => return None,
        })
    }
    pub fn size(self) -> usize {
        match self {
            DType::U8 | DType::I8 => 1,
            DType::U16 | DType::I16 => 2,
            DType::U32 | DType::I32 | DType::F32 => 4,
            DType::U64 | DType::I64 | DType::F64 | DType::C64 => 8,
            DType::C128 => 16,
        }
    }
    pub fn name(self) -> &'static str {
        match self {
            DType::U8 => "uint8",
            DType::I8 => "int8",
            DType::U16 => "uint16",
            DType::I16 => "int16",
            DType::U32 => "uint32",
            DType::I32 => "int32",
            DType::U64 => "uint64",
            DType::I64 => "int64",
            DType::F32 => "float32",
            DType::F64 => "float64",
            DType::C64 => "complex64",
            DType::C128 => "complex128",
        }
    }
    /// numpy descr, for .npy files
    pub fn descr(self) -> &'static str {
        match self {
            DType::U8 => "|u1",
            DType::I8 => "|i1",
            DType::U16 => "<u2",
            DType::I16 => "<i2",
            DType::U32 => "<u4",
            DType::I32 => "<i4",
            DType::U64 => "<u8",
            DType::I64 => "<i8",
            DType::F32 => "<f4",
            DType::F64 => "<f8",
            DType::C64 => "<c8",
            DType::C128 => "<c16",
        }
    }
    pub fn is_int(self) -> bool {
        !matches!(self, DType::F32 | DType::F64 | DType::C64 | DType::C128)
    }
    pub fn is_complex(self) -> bool {
        matches!(self, DType::C64 | DType::C128)
    }
}

/// Which part of a complex value is shown
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Part {
    Abs,
    Real,
    Imag,
    Phase,
}

impl Part {
    pub fn next(self) -> Part {
        match self {
            Part::Abs => Part::Real,
            Part::Real => Part::Imag,
            Part::Imag => Part::Phase,
            Part::Phase => Part::Abs,
        }
    }
    pub fn name(self) -> &'static str {
        match self {
            Part::Abs => "|z|",
            Part::Real => "real",
            Part::Imag => "imag",
            Part::Phase => "phase",
        }
    }
}

/// The newest frame of an SHM, as shown: one slice of a cube, one part of a complex value.
pub struct Frame {
    pub shape: Vec<usize>, // the SHM's
    pub rows: usize,       // the view: rows x cols (a vector: 1 x n)
    pub cols: usize,
    pub data: Vec<f64>,
    pub raw: Vec<u8>, // the whole frame as in the SHM (for .npy)
    pub dtype: DType,
    pub cnt0: u64,
    pub cnt1: u64,
    pub cnt2: u64,
    pub ts: f64, // write time, s since the epoch (0: none)
    pub depth: usize, // cube: number of slices, else 0
    pub slice: usize,
}

/// One SHM: described from its header (daoShmInfo), opened (daoShmOpen) when its frames
/// or semaphores are read.
pub struct ShmFile {
    pub path: PathBuf,
    shm: RefCell<Option<Shm>>,
    creation_time: f64,
    fsize: u64,
    pub naxis: usize,
    pub shape: Vec<usize>,
    pub nelement: usize,
    pub dtype: Option<DType>,
    pub fifo: usize,
    pub nsem: usize,
    pub gpu: bool,
    pub mirror: bool,
    pub readable: bool,
    seg_bytes: usize,
    // update rate, measured by the scan
    pub rate: f64,
    rate_cnt: u64,
    rate_t: Instant,
}

fn rd<const N: usize>(b: &[u8], off: usize) -> [u8; N] {
    let mut a = [0u8; N];
    a.copy_from_slice(&b[off..off + N]);
    a
}

impl ShmFile {
    pub fn open(path: &Path) -> Result<ShmFile, String> {
        let i = daobase::info(&path.to_string_lossy()).map_err(|e| {
            if e as i32 == daobase::sys::DAO_NOTREADY { "being created, or truncated".to_string() } else { "not a dao SHM (or another layout)".to_string() }
        })?;
        let naxis = (i.naxis as usize).clamp(1, 3);
        let shape: Vec<usize> = i.size[..naxis].iter().map(|&n| n as usize).collect();
        let nelement = i.nelement as usize;
        let dtype = DType::from_atype(i.atype);
        let seg_bytes = nelement * dtype.map(|d| d.size()).unwrap_or(1);
        let readable = dtype.is_some() && shape.iter().product::<usize>() == nelement;
        Ok(ShmFile {
            path: path.to_path_buf(),
            shm: RefCell::new(None),
            creation_time: i.creation_time,
            fsize: i.file_size,
            naxis,
            shape,
            nelement,
            dtype,
            fifo: (i.fifo_size as usize).max(1),
            nsem: i.nsem as usize,
            gpu: i.gpu,
            mirror: i.gpu_flags & DAO_GPU_MIRROR != 0,
            readable,
            seg_bytes,
            rate: 0.0,
            rate_cnt: i.cnt0,
            rate_t: Instant::now(),
        })
    }

    /// The header now (daoShmInfo: nothing opened)
    fn info(&self) -> Option<daobase::Info> {
        daobase::info(&self.path.to_string_lossy()).ok()
    }

    /// The libdao handle, opened at the first need (frames, semaphores)
    fn handle(&self) -> Option<RefMut<'_, Shm>> {
        let mut h = self.shm.borrow_mut();
        if h.is_none() {
            *h = Some(Shm::open(&self.path.to_string_lossy()).ok()?);
        }
        Some(RefMut::map(h, |o| o.as_mut().unwrap()))
    }

    pub fn cnt0(&self) -> u64 {
        if let Some(s) = self.shm.borrow_mut().as_mut() {
            return s.counter();
        }
        self.info().map_or(0, |i| i.cnt0)
    }

    /// file removed or recreated: daoShmIsStale once opened, else its header changed
    pub fn stale(&self) -> bool {
        if !self.path.exists() {
            return true;
        }
        if let Some(s) = self.shm.borrow_mut().as_mut() {
            return s.is_stale();
        }
        match self.info() {
            Some(i) => i.creation_time != self.creation_time || i.file_size != self.fsize,
            None => true,
        }
    }

    pub fn update_rate(&mut self) {
        let now = Instant::now();
        let dt = now.duration_since(self.rate_t).as_secs_f64();
        if dt >= 0.5 {
            let c = self.cnt0();
            self.rate = if c >= self.rate_cnt { (c - self.rate_cnt) as f64 / dt } else { 0.0 };
            self.rate_cnt = c;
            self.rate_t = now;
        }
    }

    /// The newest frame (slice `slice` of a cube, `part` of complex values), copied out
    /// (daoShmGetData) and retried when a write was going on during the copy.
    pub fn read_frame(&self, slice: usize, part: Part) -> Option<Frame> {
        let dtype = self.dtype?;
        if !self.readable {
            return None;
        }
        let mut shm = self.handle()?;
        let mut raw = vec![0u8; self.seg_bytes];
        let mut m = shm.metadata(None);
        for _ in 0..4 {
            m = shm.metadata(None);
            let b = shm.get_bytes().ok()?;
            if b.len() != raw.len() {
                return None;
            }
            raw.copy_from_slice(b);
            let m2 = shm.metadata(None);
            if m.cnt0 == m2.cnt0 && !m2.write {
                break;
            }
        }
        drop(shm);
        let (depth, rows, cols) = match self.shape.len() {
            1 => (0, 1, self.shape[0]),
            2 if self.shape[1] == 1 => (0, 1, self.shape[0]), // (n, 1): a vector
            2 => (0, self.shape[0], self.shape[1]),
            _ => (self.shape[0], self.shape[1], self.shape[2]),
        };
        let slice = if depth > 0 { slice.min(depth - 1) } else { 0 };
        let n = rows * cols;
        let first = slice * n;
        let es = dtype.size();
        let mut data = Vec::with_capacity(n);
        for i in first..first + n {
            let o = i * es;
            let b = &raw[o..o + es];
            let v = match dtype {
                DType::U8 => b[0] as f64,
                DType::I8 => b[0] as i8 as f64,
                DType::U16 => u16::from_le_bytes([b[0], b[1]]) as f64,
                DType::I16 => i16::from_le_bytes([b[0], b[1]]) as f64,
                DType::U32 => u32::from_le_bytes(rd(b, 0)) as f64,
                DType::I32 => i32::from_le_bytes(rd(b, 0)) as f64,
                DType::U64 => u64::from_le_bytes(rd(b, 0)) as f64,
                DType::I64 => i64::from_le_bytes(rd(b, 0)) as f64,
                DType::F32 => f32::from_le_bytes(rd(b, 0)) as f64,
                DType::F64 => f64::from_le_bytes(rd(b, 0)),
                DType::C64 => cpart(f32::from_le_bytes(rd(b, 0)) as f64, f32::from_le_bytes(rd(b, 4)) as f64, part),
                DType::C128 => cpart(f64::from_le_bytes(rd(b, 0)), f64::from_le_bytes(rd(b, 8)), part),
            };
            data.push(v);
        }
        Some(Frame {
            shape: self.shape.clone(),
            rows,
            cols,
            data,
            raw,
            dtype,
            cnt0: m.cnt0,
            cnt1: m.cnt1,
            cnt2: m.cnt2,
            ts: m.atime_ns as f64 * 1e-9,
            depth,
            slice,
        })
    }

    /// Every metadata field worth showing, as (name, value), from the header (daoShmInfo)
    pub fn meta(&self) -> Vec<(String, String)> {
        let m = match self.info() {
            Some(m) => m,
            None => return vec![("path".into(), self.path.display().to_string()), ("state".into(), "gone".into())],
        };
        let shape = self.shape.iter().map(|s| s.to_string()).collect::<Vec<_>>().join("x");
        let mut v = vec![
            ("path".into(), self.path.display().to_string()),
            ("name".into(), m.name.clone()),
            ("shape".into(), format!("{} (naxis {})", shape, self.naxis)),
            ("type".into(), format!("{} (atype {})", self.dtype.map(|d| d.name()).unwrap_or("?"), m.atype)),
            ("elements".into(), self.nelement.to_string()),
            ("bytes".into(), format!("{} per frame, file {}", self.seg_bytes, m.file_size)),
            ("cnt0".into(), m.cnt0.to_string()),
            ("cnt1".into(), m.cnt1.to_string()),
            ("cnt2".into(), m.cnt2.to_string()),
            ("rate".into(), format!("{:.1} Hz", self.rate)),
            ("written".into(), fmt_time(m.atime_ns as f64 * 1e-9)),
            ("created".into(), fmt_time(m.creation_time)),
            ("semaphores".into(), self.nsem.to_string()),
            (
                "FIFO".into(),
                if self.fifo > 1 { format!("{} frames, last {}", self.fifo, m.fifo_last_written) } else { "no".into() },
            ),
            ("write flag".into(), (m.write as u8).to_string()),
            ("keywords".into(), m.nbkw.to_string()),
            ("layout".into(), m.layout.to_string()),
        ];
        if self.gpu {
            v.push((
                "GPU".into(),
                format!(
                    "device {}, {} bytes, {}",
                    m.gpu_device,
                    m.gpu_size,
                    if self.mirror { "host copy kept current" } else { "host copy refreshed by libdao" }
                ),
            ));
        }
        v
    }

    /// The semaphores a reader holds: sem -> PIDs and their commands (empty: taken, process
    /// not visible; the PIDs are found on Linux). libdao: daoShmSemInUse.
    pub fn sem_users(&self) -> Option<Vec<(usize, Vec<(i32, String)>)>> {
        let users = self.handle()?.sem_users();
        Some(
            users
                .into_iter()
                .map(|(s, pids)| (s as usize, pids.into_iter().map(|p| (p, process_command(p))).collect()))
                .collect(),
        )
    }
}

fn cpart(re: f64, im: f64, part: Part) -> f64 {
    match part {
        Part::Abs => re.hypot(im),
        Part::Real => re,
        Part::Imag => im,
        Part::Phase => im.atan2(re),
    }
}

pub fn process_command(pid: i32) -> String {
    std::fs::read(format!("/proc/{}/cmdline", pid))
        .map(|b| String::from_utf8_lossy(&b).replace('\0', " ").trim().to_string())
        .unwrap_or_default()
}

pub fn now_epoch() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

fn fmt_time(t: f64) -> String {
    if t <= 0.0 {
        return "-".into();
    }
    let secs = t as libc::time_t;
    // SAFETY: localtime_r with valid pointers
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    unsafe { libc::localtime_r(&secs, &mut tm) };
    format!(
        "{:04}-{:02}-{:02} {:02}:{:02}:{:02}.{:06}",
        tm.tm_year + 1900,
        tm.tm_mon + 1,
        tm.tm_mday,
        tm.tm_hour,
        tm.tm_min,
        tm.tm_sec,
        ((t.fract()) * 1e6) as u64
    )
}

/// The SHM files of the watched directories, rescanned every second.
pub struct Registry {
    pub dirs: Vec<PathBuf>,
    pub files: Vec<ShmFile>,           // sorted by path
    pub errors: Vec<(PathBuf, String)>, // files that are not readable SHMs
}

impl Registry {
    pub fn new(dirs: Vec<PathBuf>) -> Registry {
        let mut r = Registry { dirs, files: Vec::new(), errors: Vec::new() };
        r.scan();
        r
    }

    pub fn scan(&mut self) {
        let mut seen: Vec<PathBuf> = Vec::new();
        for d in &self.dirs {
            if let Ok(rd) = std::fs::read_dir(d) {
                for e in rd.flatten() {
                    let p = e.path();
                    if p.to_string_lossy().ends_with(".im.shm") {
                        seen.push(p);
                    }
                }
            }
        }
        seen.sort();
        // drop the vanished and the recreated
        self.files.retain(|f| seen.contains(&f.path) && !f.stale());
        self.errors.retain(|(p, _)| seen.contains(p));
        for p in &seen {
            if self.files.iter().any(|f| &f.path == p) {
                continue;
            }
            match ShmFile::open(p) {
                Ok(f) => {
                    self.errors.retain(|(q, _)| q != p);
                    self.files.push(f);
                }
                Err(e) => {
                    if !self.errors.iter().any(|(q, _)| q == p) {
                        self.errors.push((p.clone(), e));
                    }
                }
            }
        }
        self.files.sort_by(|a, b| a.path.cmp(&b.path));
        for f in self.files.iter_mut() {
            f.update_rate();
        }
    }

    pub fn get(&self, path: &Path) -> Option<&ShmFile> {
        self.files.iter().find(|f| f.path == path)
    }
}

/// .npy (version 1.0) of a frame: the SHM's own type and shape
pub fn npy_bytes(f: &Frame) -> Vec<u8> {
    let shape = match f.shape.len() {
        1 => format!("({},)", f.shape[0]),
        _ => format!("({})", f.shape.iter().map(|s| s.to_string()).collect::<Vec<_>>().join(", ")),
    };
    let mut header = format!("{{'descr': '{}', 'fortran_order': False, 'shape': {}, }}", f.dtype.descr(), shape);
    let total = 10 + header.len() + 1;
    let pad = (64 - total % 64) % 64;
    header.push_str(&" ".repeat(pad));
    header.push('\n');
    let mut out = Vec::with_capacity(10 + header.len() + f.raw.len());
    out.extend_from_slice(b"\x93NUMPY\x01\x00");
    out.extend_from_slice(&(header.len() as u16).to_le_bytes());
    out.extend_from_slice(header.as_bytes());
    out.extend_from_slice(&f.raw);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_through_libdao() {
        let p = "/tmp/daoShmCoreTest.im.shm";
        let _ = std::fs::remove_file(p);
        let mut w = Shm::create::<f32>(p, &[2, 3]).unwrap();
        w.set_data(&[1.0f32, 2.0, 3.0, 4.0, 5.0, 6.0]).unwrap();
        let f = ShmFile::open(Path::new(p)).unwrap();
        assert!(f.shm.borrow().is_none()); // described from its header, not opened
        assert_eq!(f.shape, vec![2, 3]);
        assert_eq!(f.dtype, Some(DType::F32));
        assert!(f.readable && !f.gpu);
        assert_eq!(f.cnt0(), 1);
        let fr = f.read_frame(0, Part::Abs).unwrap();
        assert_eq!((fr.rows, fr.cols), (2, 3));
        assert_eq!(fr.data, vec![1.0, 2.0, 3.0, 4.0, 5.0, 6.0]);
        assert_eq!(fr.raw.len(), 24);
        assert!(fr.ts > 0.0);
        assert!(f.shm.borrow().is_some()); // opened to read the frame
        assert!(f.meta().iter().any(|(k, v)| k == "cnt0" && v == "1"));
        assert!(!f.stale());
        drop(w);
        drop(f);
        let _ = std::fs::remove_file(p);
        let stem = "sem.daoShmCoreTest_";
        if let Ok(rd) = std::fs::read_dir("/dev/shm") {
            for e in rd.flatten() {
                if e.file_name().to_string_lossy().starts_with(stem) {
                    let _ = std::fs::remove_file(e.path());
                }
            }
        }
    }

    #[test]
    fn npy_header_aligned() {
        let f = Frame {
            shape: vec![3, 4],
            rows: 3,
            cols: 4,
            data: vec![0.0; 12],
            raw: vec![0u8; 48],
            dtype: DType::F32,
            cnt0: 0,
            cnt1: 0,
            cnt2: 0,
            ts: 0.0,
            depth: 0,
            slice: 0,
        };
        let b = npy_bytes(&f);
        let hl = u16::from_le_bytes([b[8], b[9]]) as usize;
        assert_eq!((10 + hl) % 64, 0);
        assert_eq!(b.len(), 10 + hl + 48);
    }
}
