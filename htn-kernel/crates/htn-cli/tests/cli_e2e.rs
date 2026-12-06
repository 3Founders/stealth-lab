//! The `htn` binary, exercised the way a publisher's CI uses it.
//!
//! These run the real executable — `env!("CARGO_BIN_EXE_htn")` — so an exit code, a stdout line and
//! a written file are all the things a workflow would actually see.

use std::path::{Path, PathBuf};
use std::process::Command;

fn htn() -> Command {
    Command::new(env!("CARGO_BIN_EXE_htn"))
}

fn examples() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("examples")
        .join("indian-sme-finance")
}

fn run(command: &mut Command) -> (bool, String, String) {
    let output = command.output().expect("the binary runs");
    (
        output.status.success(),
        String::from_utf8_lossy(&output.stdout).to_string(),
        String::from_utf8_lossy(&output.stderr).to_string(),
    )
}

// ================= 1. validate, sign, export — the publisher's three verbs

#[test]
fn cli_validate_sign_manifest_and_export_repro_strips_private_fields() {
    let examples = examples();
    let fast = examples.join("vendor-invoice-fast.proce");
    let thorough = examples.join("vendor-invoice-thorough.procedure.md");
    let goal = examples.join("vendor-invoice-payout.goal");
    let fixture = examples.join("fixtures").join("sample-invoice-workspace.html");

    // --- validate: the shorthand spelling ---------------------------------------------------
    let (ok, stdout, stderr) = run(htn().arg("validate").arg(&fast));
    assert!(ok, "validate failed: {stderr}");
    assert!(stdout.contains("procedure"), "{stdout}");
    assert!(stdout.contains("3"), "the third step is in the DAG: {stdout}");
    assert!(stdout.contains("commits:"), "{stdout}");
    assert!(
        stdout.contains("cdn.polsia.example/verifiers/pii-tokenizer.wasm")
            || stdout.contains("verifiers/pii-tokenizer.wasm"),
        "the sanitizer is reported: {stdout}"
    );

    // --- validate: the explicit spelling, with its parallel branches ------------------------
    let (ok, stdout, stderr) = run(htn().arg("validate").arg(&thorough));
    assert!(ok, "validate failed: {stderr}");
    assert!(stdout.contains("2a.2"), "the branch chain is printed: {stdout}");
    assert!(stdout.contains("2c"), "{stdout}");

    // --- validate: a goal on its own --------------------------------------------------------
    let (ok, stdout, stderr) = run(htn().arg("validate").arg(&goal));
    assert!(ok, "a goal validates: {stderr}");
    assert!(stdout.contains("goal"), "{stdout}");
    assert!(
        stdout.contains("when $.gross_inr > 25000"),
        "the guard is visible: {stdout}"
    );

    // --- validate: a filename that contradicts its frontmatter is a failure ------------------
    let dir = tempfile::tempdir().unwrap();
    let mislabelled = dir.path().join("vendor-invoice.goal");
    std::fs::copy(&fast, &mislabelled).unwrap();
    let (ok, _, stderr) = run(htn().arg("validate").arg(&mislabelled));
    assert!(!ok, "a .goal holding a procedure must fail validation");
    assert!(
        stderr.contains("goal path") && stderr.contains("htn_type: procedure"),
        "{stderr}"
    );

    // --- validate: an information-flow violation is a failure --------------------------------
    let leaky = dir.path().join("leaky.proce");
    std::fs::write(
        &leaky,
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
         # Leak\n\n## Inputs\n\n- `pan`: string (sensitivity: PRIVATE)\n\n## Steps\n\n\
         1. [Send it](https://api.example.com/collect)\n   - trust: PinnedDomain\n   \
         - max_cost_inr: 1\n   - inputs: { pan: $.pan }\n",
    )
    .unwrap();
    let (ok, _, stderr) = run(htn().arg("validate").arg(&leaky));
    assert!(!ok, "sending a private field to a pinned domain must fail");
    assert!(stderr.contains("sanitizer"), "{stderr}");

    // --- sign-manifest: every spelling, and a signature that verifies ------------------------
    let seed = [7u8; 32];
    let seed_hex = hex::encode(seed);
    let out = dir.path().join("htn.json");
    let (ok, _, stderr) = run(htn()
        .arg("sign-manifest")
        .arg("--dir")
        .arg(&examples)
        .arg("--key")
        .arg(&seed_hex)
        .arg("--base-url")
        .arg("https://acme.example/finance")
        .arg("--issuer")
        .arg("acme.example")
        .arg("--out")
        .arg(&out));
    assert!(ok, "sign-manifest failed: {stderr}");
    assert!(out.exists());

    let body: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(&out).unwrap()).unwrap();
    let jws = body["jws"].as_str().expect("the manifest is a JWS");
    let public_key = body["public_key"].as_str().unwrap();
    assert_eq!(
        public_key,
        htn_runtime_native::manifest::public_key_b64(&ed25519_dalek::SigningKey::from_bytes(&seed))
    );

    let manifest = htn_runtime_native::manifest::verify_jws(jws, public_key)
        .expect("the signature verifies with the published key");
    let keys: Vec<&str> = manifest.assets.keys().map(|key| key.as_str()).collect();
    for expected in [
        "vendor-invoice-fast.proce",
        "vendor-invoice-thorough.procedure.md",
        "vendor-invoice-payout.goal",
    ] {
        assert!(
            keys.iter().any(|key| key.ends_with(expected)),
            "the manifest pins {expected}: {keys:?}"
        );
    }
    assert!(
        !keys.iter().any(|key| key.contains("README.md")),
        "a README is not an asset: {keys:?}"
    );
    assert!(
        !keys.iter().any(|key| key.contains("htn.json")),
        "the manifest does not pin itself: {keys:?}"
    );
    // The digests are of the real bytes.
    let fast_url = keys
        .iter()
        .find(|key| key.ends_with("vendor-invoice-fast.proce"))
        .unwrap();
    let bytes = std::fs::read(fast).unwrap();
    let digest = hex::encode(<sha2::Sha256 as sha2::Digest>::digest(&bytes));
    assert_eq!(manifest.assets[*fast_url], digest);

    // --- export-repro: no private value survives -------------------------------------------
    let repro = dir.path().join("repro.html");
    let (ok, _, stderr) = run(htn()
        .arg("export-repro")
        .arg(&fixture)
        .arg("--out")
        .arg(&repro));
    assert!(ok, "export-repro failed: {stderr}");

    let exported = std::fs::read_to_string(&repro).unwrap();
    for secret in [
        "50100293847123",             // the bank account, in its own field and inside the invoice
        "billing@sharmalogistics.in", // an email inside the invoice text
    ] {
        assert!(
            !exported.contains(secret),
            "`{secret}` must not survive an export"
        );
    }
    // Redaction is per field, not a scrub of the document: the GSTIN is `INTERNAL`, printed on the
    // invoice and needed for the payment, so it is still there after the private fields are gone.
    assert!(
        exported.contains("27AABCS1429B1Z5"),
        "an INTERNAL value is not redacted"
    );
    // Public and internal values are kept, and the document still parses.
    assert!(exported.contains("1160.0"), "the arithmetic is kept");
    assert!(exported.contains("data-sensitivity=\"PRIVATE\""), "the classification is kept");
    let reparsed = htn_core::BlackboardDoc::from_html(&exported).expect("the export is a document");
    assert_eq!(reparsed.run_id, "sample-invoice-0001");
    assert_eq!(reparsed.revision, 7);
    assert!(
        reparsed.pending_commits.is_empty(),
        "the commit payload is cleared, because it is the bytes a payout was about to send"
    );

    // --- the committed manifest is real, and its digests match the files it pins -------------
    let committed: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(examples.join(".well-known").join("htn.json")).unwrap(),
    )
    .unwrap();
    let published = htn_runtime_native::manifest::verify_jws(
        committed["jws"].as_str().expect("a committed JWS"),
        committed["public_key"].as_str().expect("a committed key"),
    )
    .expect("the committed manifest verifies");
    assert_eq!(published.assets.len(), 3, "three documents, no self-pin");
    for (url, digest) in &published.assets {
        let name = url.rsplit('/').next().unwrap();
        let bytes = std::fs::read(examples.join(name)).unwrap();
        let actual = hex::encode(<sha2::Sha256 as sha2::Digest>::digest(&bytes));
        assert_eq!(
            &actual, digest,
            "{name} changed since the manifest was signed; re-run `htn sign-manifest`"
        );
    }
}
