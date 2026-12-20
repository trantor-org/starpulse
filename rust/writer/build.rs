//! Copies the packaged machine schema and files into `OUT_DIR` for `include_str!`: cargo records a file rustc reads from
//! the checkout by its absolute path, so a shared target compiled the writer again once that checkout was removed.

use std::{env, fs, path::PathBuf};

fn main() {
    let out = PathBuf::from(env::var_os("OUT_DIR").expect("cargo sets OUT_DIR"));
    for file in [
        "schemas/machine.schema.json",
        "machines/ci.yaml",
        "machines/task-actor.yaml",
        "machines/pull-request.yaml",
        "machines/milestone.yaml",
    ] {
        let source = PathBuf::from("../../starpulse").join(file);
        println!("cargo::rerun-if-changed={}", source.display());
        let text = fs::read(&source).expect("a packaged file");
        let name = source.file_name().expect("a file name");
        fs::write(out.join(name), text).expect("OUT_DIR is writable");
    }
}
