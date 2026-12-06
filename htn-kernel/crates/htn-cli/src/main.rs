//! `htn` — the Open Polsia publisher and developer CLI.
//!
//! ```text
//! htn validate  vendor-invoice-fast.proce
//! htn run       vendor-invoice-fast.proce --goal vendor-invoice-payout.goal --inputs invoice.json
//! htn run       vendor-invoice-fast.proce --mode cloud --server http://127.0.0.1:8765
//! htn sign-manifest --dir examples/indian-sme-finance --base-url https://acme.github.io/finance
//! htn export-repro workspace.html --out repro.html
//! ```
//!
//! Exit codes are the contract a CI job reads: `0` succeeded, `1` a validation or run failure, `2`
//! the arguments were wrong.

use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand};

#[derive(Parser)]
#[command(
    name = "htn",
    version,
    about = "Open Polsia: validate, run, sign and export hypertext workflows"
)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Parse a workflow, run the information-flow checks, and print the fork-join DAG.
    Validate {
        /// A .procedure.md, procedure.md, .proce, .goal.md, goal.md or .goal file.
        file: PathBuf,
        /// The goal that verifies it.
        #[arg(long)]
        goal: Option<PathBuf>,
    },
    /// Run a workflow locally, or submit it to a Cloud Canvas server.
    Run {
        file: PathBuf,
        #[arg(long)]
        goal: Option<PathBuf>,
        /// A JSON object of input values.
        #[arg(long)]
        inputs: Option<PathBuf>,
        /// `local` (this machine) or `cloud` (a server).
        #[arg(long, default_value = "local")]
        mode: String,
        /// The server's base URL, for `--mode cloud`.
        #[arg(long)]
        server: Option<String>,
        /// Where to write the final workspace.html. Prints it to stdout when omitted.
        #[arg(long)]
        out: Option<PathBuf>,
    },
    /// Hash every hypertext and .wasm file in a directory and sign the index.
    SignManifest {
        /// The directory to publish.
        #[arg(long)]
        dir: PathBuf,
        /// A 32-byte Ed25519 seed, hex.
        #[arg(long)]
        key: Option<String>,
        /// A file holding the seed, hex.
        #[arg(long)]
        key_file: Option<PathBuf>,
        /// The URL the directory will be served from. Asset keys are `{base}/{relative path}`.
        #[arg(long)]
        base_url: String,
        /// The issuer name recorded in the manifest.
        #[arg(long, default_value = "open-polsia")]
        issuer: String,
        /// Defaults to `<dir>/.well-known/htn.json`.
        #[arg(long)]
        out: Option<PathBuf>,
    },
    /// Replace every private value in a workspace.html with a placeholder.
    ExportRepro {
        file: PathBuf,
        /// Defaults to stdout.
        #[arg(long)]
        out: Option<PathBuf>,
    },
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    match run(cli) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("htn: {error}");
            ExitCode::FAILURE
        }
    }
}

fn run(cli: Cli) -> Result<(), String> {
    match cli.command {
        Command::Validate { file, goal } => {
            let report = htn_cli::validate(&file, goal.as_deref())?;
            print!("{}", report.render());
            Ok(())
        }

        Command::Run {
            file,
            goal,
            inputs,
            mode,
            server,
            out,
        } => {
            let progress = |coord: &str, status: &str| {
                eprintln!("  {coord:<8} {status}");
            };
            let summary = match mode.as_str() {
                "local" => {
                    run_blocking(htn_cli::run_local(
                        &file,
                        goal.as_deref(),
                        inputs.as_deref(),
                        progress,
                    ))?
                }
                "cloud" => {
                    let server = server.ok_or_else(|| {
                        "`--mode cloud` needs `--server <url>`".to_string()
                    })?;
                    run_blocking(htn_cli::run_cloud(
                        &server,
                        &file,
                        goal.as_deref(),
                        inputs.as_deref(),
                        progress,
                    ))?
                }
                other => {
                    return Err(format!("unknown --mode `{other}`; use `local` or `cloud`"))
                }
            };

            match &out {
                Some(path) => {
                    std::fs::write(path, &summary.workspace_html)
                        .map_err(|e| format!("{}: {e}", path.display()))?;
                    eprintln!(
                        "{}  revision {}  ₹{:.4} settled  → {}",
                        summary.status,
                        summary.revision,
                        summary.settled_inr,
                        path.display()
                    );
                }
                None => print!("{}", summary.workspace_html),
            }
            if matches!(summary.status.as_str(), "ROLLED_BACK" | "FAILED") {
                return Err(format!("the run ended {}", summary.status));
            }
            Ok(())
        }

        Command::SignManifest {
            dir,
            key,
            key_file,
            base_url,
            issuer,
            out,
        } => {
            let seed = htn_cli::parse_seed(key.as_deref(), key_file.as_deref())?;
            let signed = htn_cli::sign_manifest(&dir, seed, &base_url, &issuer)?;
            let out = out.unwrap_or_else(|| dir.join(".well-known").join("htn.json"));
            if let Some(parent) = out.parent() {
                std::fs::create_dir_all(parent)
                    .map_err(|e| format!("{}: {e}", parent.display()))?;
            }
            let body = serde_json::json!({
                "jws": signed.jws,
                "public_key": signed.public_key_b64,
            });
            std::fs::write(
                &out,
                serde_json::to_string_pretty(&body).map_err(|e| e.to_string())?,
            )
            .map_err(|e| format!("{}: {e}", out.display()))?;

            eprintln!(
                "signed {} assets for {} → {}",
                signed.files.len(),
                signed.manifest.issuer,
                out.display()
            );
            eprintln!("public key: {}", signed.public_key_b64);
            Ok(())
        }

        Command::ExportRepro { file, out } => {
            let html = std::fs::read_to_string(&file)
                .map_err(|e| format!("{}: {e}", file.display()))?;
            let clean = htn_cli::export_repro(&html)?;
            match out {
                Some(path) => {
                    std::fs::write(&path, &clean)
                        .map_err(|e| format!("{}: {e}", path.display()))?;
                    eprintln!("wrote {} ({} bytes)", path.display(), clean.len());
                }
                None => print!("{clean}"),
            }
            Ok(())
        }
    }
}

/// The CLI is a synchronous `main`; a small runtime is the least surprising way to run one.
fn run_blocking<F, T>(future: F) -> Result<T, String>
where
    F: std::future::Future<Output = Result<T, String>>,
{
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|e| e.to_string())?
        .block_on(future)
}
