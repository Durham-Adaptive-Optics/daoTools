//! The SHMs go through libdao (daoShmCore, daoBase's Rust client): the binary finds the
//! libdao of $DAOROOT at run time with no LD_LIBRARY_PATH (an rpath).

use std::path::Path;

fn main() {
    println!("cargo:rerun-if-env-changed=DAOROOT");
    println!("cargo:rerun-if-env-changed=DAO_LIB_DIR");
    let mut dirs: Vec<String> = Vec::new();
    if let Ok(d) = std::env::var("DAO_LIB_DIR") {
        dirs.push(d);
    }
    if let Ok(root) = std::env::var("DAOROOT") {
        dirs.push(format!("{}/lib", root));
        dirs.push(format!("{}/lib64", root));
    }
    for d in dirs.iter().filter(|d| Path::new(d).is_dir()) {
        println!("cargo:rustc-link-arg-bins=-Wl,-rpath,{}", d);
    }
}
