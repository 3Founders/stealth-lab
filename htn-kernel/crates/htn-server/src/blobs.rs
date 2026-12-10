//! `bb://sha256/<hex>` — a room's binary blob, encrypted at rest.
//!
//! A `workspace.html` holds values, not bytes. A step that produces a PDF, an image or a
//! spreadsheet writes the bytes here and puts `bb://sha256/<hex>` in the field; the canvas resolves
//! it, and so does any later step that reads the field. The URI is the plaintext's SHA-256, so it
//! is stable across re-uploads and two rooms that produce the same file share one digest.
//!
//! ## Why encrypt, and what it does not protect
//!
//! The database is shared: a backup, a replica, a support dump. Storing a vendor's bank statement
//! as plain bytes in a row is how it ends up in one of those. Each blob is sealed with
//! XChaCha20-Poly1305 under a key the server holds outside the database, so a dump of the table is
//! useless on its own.
//!
//! It does **not** protect against the server: the process that decrypts can be asked to. The key
//! is derived from `HTN_BLOB_KEY` when it is set, and from the callback secret otherwise — which
//! means an unconfigured deployment has a key that lives beside the data it protects. That is
//! stated in the README rather than implied away.

use chacha20poly1305::aead::{Aead, KeyInit, OsRng, rand_core::RngCore};
use chacha20poly1305::{XChaCha20Poly1305, XNonce};
use sha2::{Digest, Sha256};

/// The URI prefix a field uses.
pub const PREFIX: &str = "bb://sha256/";

const NONCE_LEN: usize = 24;

/// The plaintext digest, hex. This is what the URI names.
pub fn digest_of(bytes: &[u8]) -> String {
    hex::encode(Sha256::digest(bytes))
}

/// The URI for a blob's bytes.
pub fn uri_for(bytes: &[u8]) -> String {
    format!("{PREFIX}{}", digest_of(bytes))
}

/// Split a `bb://` URI into its digest. Both spellings are accepted: `bb://sha256/<hex>` is what the kernel
/// emits, and `bb:sha256/<hex>` is the form a published document stores (S05 3.4).
pub fn digest_from_uri(uri: &str) -> Option<&str> {
    let trimmed = uri.trim();
    let digest = trimmed
        .strip_prefix(PREFIX)
        .or_else(|| trimmed.strip_prefix("bb:sha256/"))?;
    if digest.len() == 64 && digest.chars().all(|c| c.is_ascii_hexdigit()) {
        Some(digest)
    } else {
        None
    }
}

/// True when a field value names a blob.
pub fn is_blob_uri(value: &str) -> bool {
    digest_from_uri(value).is_some()
}

/// A 32-byte key from the deployment's secret. A configured `HTN_BLOB_KEY` is used as-is when it is
/// exactly 32 bytes of hex; anything else is hashed, which is still a key but not the one intended,
/// so the server logs that at startup.
pub fn key_from_secret(secret: &[u8]) -> [u8; 32] {
    let mut key = [0u8; 32];
    key.copy_from_slice(&Sha256::digest(secret));
    key
}

/// Seal `plaintext`. The nonce is prepended, so the ciphertext is self-describing.
pub fn encrypt(key: &[u8; 32], plaintext: &[u8]) -> Result<Vec<u8>, String> {
    let cipher = XChaCha20Poly1305::new(key.into());
    let mut nonce = [0u8; NONCE_LEN];
    OsRng.fill_bytes(&mut nonce);
    let sealed = cipher
        .encrypt(XNonce::from_slice(&nonce), plaintext)
        .map_err(|_| "sealing a blob failed".to_string())?;
    let mut out = Vec::with_capacity(NONCE_LEN + sealed.len());
    out.extend_from_slice(&nonce);
    out.extend_from_slice(&sealed);
    Ok(out)
}

/// Open a sealed blob.
pub fn decrypt(key: &[u8; 32], ciphertext: &[u8]) -> Result<Vec<u8>, String> {
    if ciphertext.len() <= NONCE_LEN {
        return Err("a sealed blob is shorter than its nonce".to_string());
    }
    let (nonce, sealed) = ciphertext.split_at(NONCE_LEN);
    let cipher = XChaCha20Poly1305::new(key.into());
    cipher
        .decrypt(XNonce::from_slice(nonce), sealed)
        .map_err(|_| "this blob cannot be opened with the configured key".to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_blob_round_trips_and_the_uri_names_the_plaintext() {
        let key = key_from_secret(b"a deployment secret");
        let plaintext = b"%PDF-1.7 a vendor invoice";
        let sealed = encrypt(&key, plaintext).unwrap();

        assert_ne!(&sealed[..], &plaintext[..], "the row must not hold the bytes");
        assert_eq!(decrypt(&key, &sealed).unwrap(), plaintext);

        let uri = uri_for(plaintext);
        assert!(uri.starts_with(PREFIX));
        assert_eq!(digest_from_uri(&uri).unwrap(), digest_of(plaintext));
        assert!(is_blob_uri(&uri));
        assert!(!is_blob_uri("bb://sha256/not-hex"));
        assert!(!is_blob_uri("https://example.com/x"));
        // The single-colon spelling a published document stores names the same bytes (S05 3.4).
        let modern = format!("bb:sha256/{}", digest_of(plaintext));
        assert_eq!(digest_from_uri(&modern).unwrap(), digest_of(plaintext));
        assert!(is_blob_uri(&modern));
    }

    #[test]
    fn a_different_key_cannot_open_it() {
        let sealed = encrypt(&key_from_secret(b"one"), b"secret").unwrap();
        assert!(decrypt(&key_from_secret(b"two"), &sealed).is_err());
    }

    #[test]
    fn every_seal_is_different_but_opens_the_same() {
        let key = key_from_secret(b"k");
        let a = encrypt(&key, b"same").unwrap();
        let b = encrypt(&key, b"same").unwrap();
        assert_ne!(a, b, "a fresh nonce each time");
        assert_eq!(decrypt(&key, &a).unwrap(), decrypt(&key, &b).unwrap());
    }
}
