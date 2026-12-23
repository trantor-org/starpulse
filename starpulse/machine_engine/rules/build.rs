//! Copies the packaged machine schema into `OUT_DIR` for `include_str!`: cargo records a file rustc reads from the
//! checkout by its absolute path, so a shared target compiled the crate again once that checkout was removed.

use std::{env, fs, path::PathBuf};

fn main() {
    let out = PathBuf::from(env::var_os("OUT_DIR").expect("cargo sets OUT_DIR"));
    let source = PathBuf::from("../machine.schema.json");
    println!("cargo::rerun-if-changed={}", source.display());
    let text = fs::read(&source).expect("the packaged schema");
    fs::write(out.join("machine.schema.json"), text).expect("OUT_DIR is writable");
}
