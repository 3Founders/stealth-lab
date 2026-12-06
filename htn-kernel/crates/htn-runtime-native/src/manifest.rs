//! `/.well-known/htn.json` — a signed manifest of the assets a run may use.
//!
//! ## The shape
//!
//! The endpoint returns a JWS (compact serialisation) whose payload is:
//!
//! ```json
//! {
//!   "issuer": "kell.org.in",
//!   "issued_at_ms": 1765000000000,
//!   "assets": { "https://cdn.example/verifiers/pii.wasm": "<sha256 hex>" }
//! }
//! ```
//!
//! The signature is Ed25519 over `base64url(header).base64url(payload)`. The host is configured
//! with the issuer's public key; it never trusts a key that arrived over the same channel as the
//! manifest.
//!
//! ## Why a digest manifest at all
//!
//! A URL is not an identity: a CDN can be re-pointed, a bucket can be overwritten. Pinning the
//! SHA-256 of the bytes means the thing that runs is the thing that was signed, and the sandbox's
//! own digest check becomes an enforcement of the manifest rather than a separate claim.
//!
//! ## Honest scope
//!
//! This authenticates *what* runs, not *that it is safe*. A signed module can still be a signed
//! bad module; the sandbox's capability-zero rule and the IFC pass are what bound the damage. The
//! manifest is also not a transparency log: there is no record of what was signed before, so a
//! compromised key can sign a new manifest and this verifier will accept it.

use std::collections::BTreeMap;

use base64::engine::general_purpose::{STANDARD, URL_SAFE_NO_PAD};
use base64::Engine as _;
use ed25519_dalek::{Signature, Signer, SigningKey, Verifier, VerifyingKey};
use serde::{Deserialize, Serialize};

use crate::HalError;

/// The JWS header this verifier accepts. `alg` is checked, so a manifest cannot downgrade itself.
const HEADER: &str = r#"{"alg":"EdDSA","typ":"JWT"}"#;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HtnManifest {
    pub issuer: String,
    #[serde(default)]
    pub issued_at_ms: u64,
    /// Absolute asset URL -> lowercase hex SHA-256.
    #[serde(default)]
    pub assets: BTreeMap<String, String>,
}

/// What a manifest asset is. The registry indexes these three kinds and nothing else.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AssetKind {
    Procedure,
    Goal,
    Wasm,
}

impl AssetKind {
    pub fn label(self) -> &'static str {
        match self {
            AssetKind::Procedure => "procedure",
            AssetKind::Goal => "goal",
            AssetKind::Wasm => "wasm",
        }
    }
}

/// Classify a path as an asset a manifest may pin, or `None`.
///
/// All six hypertext spellings are recognised — the classifier lives in
/// [`htn_core::parser::classify_path`], so the publisher CLI, the registry crawler and the step
/// router agree — plus `.wasm`.
pub fn asset_kind(path: &str) -> Option<AssetKind> {
    if let Some(kind) = htn_core::parser::classify_path(path) {
        return Some(match kind {
            htn_core::parser::HypertextKind::Procedure => AssetKind::Procedure,
            htn_core::parser::HypertextKind::Goal => AssetKind::Goal,
        });
    }
    let path = path.split(['?', '#']).next().unwrap_or("");
    if path.to_ascii_lowercase().ends_with(".wasm") {
        return Some(AssetKind::Wasm);
    }
    None
}

impl HtnManifest {
    pub fn digest_for(&self, url: &str) -> Option<&str> {
        self.assets.get(url).map(|digest| digest.as_str())
    }

    /// The assets of one kind, in a stable order.
    pub fn of_kind(&self, kind: AssetKind) -> Vec<(&str, &str)> {
        self.assets
            .iter()
            .filter(|(url, _)| asset_kind(url) == Some(kind))
            .map(|(url, digest)| (url.as_str(), digest.as_str()))
            .collect()
    }
}

/// Verify a compact JWS and return its manifest.
pub fn verify_jws(jws: &str, public_key_b64: &str) -> Result<HtnManifest, HalError> {
    let parts: Vec<&str> = jws.trim().split('.').collect();
    if parts.len() != 3 {
        return Err(HalError::Manifest(
            "a JWS has three dot-separated parts".to_string(),
        ));
    }

    let header_bytes = URL_SAFE_NO_PAD
        .decode(parts[0])
        .map_err(|e| HalError::Manifest(format!("header is not base64url: {e}")))?;
    let header: serde_json::Value = serde_json::from_slice(&header_bytes)
        .map_err(|e| HalError::Manifest(format!("header is not JSON: {e}")))?;
    if header.get("alg").and_then(|alg| alg.as_str()) != Some("EdDSA") {
        return Err(HalError::Manifest(format!(
            "only EdDSA is accepted, got {}",
            header.get("alg").unwrap_or(&serde_json::Value::Null)
        )));
    }

    let signature_bytes = URL_SAFE_NO_PAD
        .decode(parts[2])
        .map_err(|e| HalError::Manifest(format!("signature is not base64url: {e}")))?;
    let signature = Signature::from_slice(&signature_bytes)
        .map_err(|e| HalError::Manifest(format!("signature is malformed: {e}")))?;

    let key = decode_key(public_key_b64)?;
    let verifying_key = VerifyingKey::from_bytes(&key)
        .map_err(|e| HalError::Manifest(format!("public key is malformed: {e}")))?;

    let signing_input = format!("{}.{}", parts[0], parts[1]);
    verifying_key
        .verify(signing_input.as_bytes(), &signature)
        .map_err(|_| HalError::Manifest("the manifest signature does not verify".to_string()))?;

    let payload = URL_SAFE_NO_PAD
        .decode(parts[1])
        .map_err(|e| HalError::Manifest(format!("payload is not base64url: {e}")))?;
    serde_json::from_slice(&payload)
        .map_err(|e| HalError::Manifest(format!("payload is not a manifest: {e}")))
}

/// Produce a compact JWS. Used by publishers, and by the tests that prove verification works.
pub fn sign_jws(manifest: &HtnManifest, signing_key: &SigningKey) -> Result<String, HalError> {
    let header = URL_SAFE_NO_PAD.encode(HEADER.as_bytes());
    let payload_bytes = serde_json::to_vec(manifest)
        .map_err(|e| HalError::Manifest(format!("manifest is not serialisable: {e}")))?;
    let payload = URL_SAFE_NO_PAD.encode(payload_bytes);
    let signing_input = format!("{header}.{payload}");
    let signature = signing_key.sign(signing_input.as_bytes());
    Ok(format!(
        "{signing_input}.{}",
        URL_SAFE_NO_PAD.encode(signature.to_bytes())
    ))
}

/// The public half, in the same encoding the verifier accepts.
pub fn public_key_b64(signing_key: &SigningKey) -> String {
    URL_SAFE_NO_PAD.encode(signing_key.verifying_key().to_bytes())
}

fn decode_key(text: &str) -> Result<[u8; 32], HalError> {
    let bytes = URL_SAFE_NO_PAD
        .decode(text.trim())
        .or_else(|_| STANDARD.decode(text.trim()))
        .map_err(|e| HalError::Manifest(format!("public key is not base64: {e}")))?;
    bytes
        .try_into()
        .map_err(|_| HalError::Manifest("an Ed25519 public key is 32 bytes".to_string()))
}

/// Fetch and verify the manifest for an origin, returning it only if the signature holds.
pub async fn fetch_and_verify(
    client: &reqwest::Client,
    origin: &str,
    public_key_b64: &str,
) -> Result<HtnManifest, HalError> {
    fetch_verified_with_jws(client, origin, public_key_b64)
        .await
        .map(|(manifest, _)| manifest)
}

/// The same, plus the compact JWS itself, so a registry can store what it verified.
pub async fn fetch_verified_with_jws(
    client: &reqwest::Client,
    origin: &str,
    public_key_b64: &str,
) -> Result<(HtnManifest, String), HalError> {
    let url = format!("{}/.well-known/htn.json", origin.trim_end_matches('/'));
    let response = client
        .get(&url)
        .send()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url}: {e}")))?;
    if !response.status().is_success() {
        return Err(HalError::Manifest(format!(
            "GET {url} answered {}",
            response.status().as_u16()
        )));
    }
    let text = response
        .text()
        .await
        .map_err(|e| HalError::Transport(format!("GET {url} body: {e}")))?;

    // The endpoint may serve the compact JWS directly, or wrap it as `{"jws": "..."}`.
    let jws = match serde_json::from_str::<serde_json::Value>(&text) {
        Ok(value) => value
            .get("jws")
            .and_then(|jws| jws.as_str())
            .map(|jws| jws.to_string())
            .unwrap_or(text.trim().to_string()),
        Err(_) => text.trim().to_string(),
    };
    let manifest = verify_jws(&jws, public_key_b64)?;
    Ok((manifest, jws))
}
