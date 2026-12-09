//! Generate the Tauri context, but only when the desktop shell is being built.
//!
//! `tauri_build::build()` writes the generated context into `OUT_DIR`, which `tauri::generate_context!`
//! reads. Without the `desktop` feature there is no WebView and no context to generate, so the
//! script does nothing — which is what keeps `cargo test --workspace` free of a desktop toolchain.

fn main() {
    println!("cargo:rerun-if-changed=tauri.conf.json");
    println!("cargo:rerun-if-changed=web/index.html");
    #[cfg(feature = "desktop")]
    tauri_build::build();
}
