//! Build the two capability-zero verifiers for `wasm32-unknown-unknown` and drop them in `OUT_DIR`.
//!
//! They are separate crates with their own workspace roots (they must not inherit the host
//! profile), so the only way to have real bytes for the integration tests is to invoke cargo on
//! them. A dedicated `CARGO_TARGET_DIR` keeps this build out of the outer cargo's target lock.

use std::env;
use std::path::PathBuf;
use std::process::Command;

const VERIFIERS: &[(&str, &str)] = &[
    ("pii-tokenizer", "pii_tokenizer"),
    ("tds-gst-math-lint", "tds_gst_math_lint"),
    ("field-equality", "field_equality"),
];

fn main() {
    let manifest = PathBuf::from(env::var("CARGO_MANIFEST_DIR").expect("CARGO_MANIFEST_DIR"));
    let kernel = manifest
        .parent()
        .and_then(|p| p.parent())
        .expect("crate lives at <kernel>/crates/<name>")
        .to_path_buf();
    let out = PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR"));
    let target = kernel.join("target").join("verifiers");
    let cargo = env::var("CARGO").unwrap_or_else(|_| "cargo".to_string());

    for (package, lib) in VERIFIERS {
        let dir = kernel.join("verifiers").join(package);
        println!("cargo:rerun-if-changed={}", dir.join("src").display());
        println!("cargo:rerun-if-changed={}", dir.join("Cargo.toml").display());

        let status = Command::new(&cargo)
            .arg("build")
            .arg("--release")
            .arg("--target")
            .arg("wasm32-unknown-unknown")
            .arg("--manifest-path")
            .arg(dir.join("Cargo.toml"))
            .env("CARGO_TARGET_DIR", &target)
            .status()
            .unwrap_or_else(|error| panic!("could not run cargo for {package}: {error}"));
        assert!(
            status.success(),
            "building {package} for wasm32-unknown-unknown failed"
        );

        let artifact = target
            .join("wasm32-unknown-unknown")
            .join("release")
            .join(format!("{lib}.wasm"));
        let destination = out.join(format!("{package}.wasm"));
        std::fs::copy(&artifact, &destination).unwrap_or_else(|error| {
            panic!(
                "copying {} to {}: {error}",
                artifact.display(),
                destination.display()
            )
        });
    }
}
