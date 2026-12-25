//! Generates nothing: it uses the build dependencies Cargo.toml declares for their features alone.

use proc_macro2 as _;
use syn as _;

fn main() {
    println!("cargo::rerun-if-changed=build.rs");
}
