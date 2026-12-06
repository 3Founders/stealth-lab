//! `htn://human` — approvals and forms, with an HMAC-signed callback.
//!
//! The engine suspends a human step itself and mints a deterministic id. A server that accepts the
//! callback over HTTP needs something stronger: a token that proves the caller was given this
//! step, not merely that they can read the run id. That is a keyed MAC over
//! `(run_id, step_coord, revision)` with a secret only the server holds.
//!
//! ## Why HMAC and not a random id
//!
//! A random id needs a table of outstanding ids; a MAC needs nothing but the secret and the three
//! values, so a restarted server can still verify a callback it never saw issued. Binding the
//! revision means a token minted before a founder edit does not authorise an approval of the
//! post-edit state.
//!
//! ## Honest scope
//!
//! A MAC authenticates the *token*, not the person. Who holds the token is the deployment's
//! problem — a signed-in session, a magic link, a phone. This module says that rather than
//! implying it implements authentication.

use sha2::{Digest, Sha256};

/// HMAC-SHA256, implemented here so the adapter set stays free of another dependency.
pub fn hmac_sha256(secret: &[u8], message: &[u8]) -> [u8; 32] {
    const BLOCK: usize = 64;
    let mut key = [0u8; BLOCK];
    if secret.len() > BLOCK {
        key[..32].copy_from_slice(&Sha256::digest(secret));
    } else {
        key[..secret.len()].copy_from_slice(secret);
    }

    let mut inner_pad = [0x36u8; BLOCK];
    let mut outer_pad = [0x5cu8; BLOCK];
    for index in 0..BLOCK {
        inner_pad[index] ^= key[index];
        outer_pad[index] ^= key[index];
    }

    let mut inner = Sha256::new();
    inner.update(inner_pad);
    inner.update(message);
    let inner = inner.finalize();

    let mut outer = Sha256::new();
    outer.update(outer_pad);
    outer.update(inner);
    outer.finalize().into()
}

/// The token a canvas shows and a person posts back.
pub fn callback_token(secret: &[u8], run_id: &str, coord: &str, revision: u32) -> String {
    let message = format!("{run_id}|{coord}|{revision}");
    hex::encode(hmac_sha256(secret, message.as_bytes()))
}

/// Constant-time comparison, so a wrong token cannot be found one byte at a time.
pub fn verify_callback(
    secret: &[u8],
    run_id: &str,
    coord: &str,
    revision: u32,
    token: &str,
) -> bool {
    let expected = callback_token(secret, run_id, coord, revision);
    constant_time_eq(expected.as_bytes(), token.as_bytes())
}

fn constant_time_eq(left: &[u8], right: &[u8]) -> bool {
    if left.len() != right.len() {
        return false;
    }
    let mut difference = 0u8;
    for (a, b) in left.iter().zip(right.iter()) {
        difference |= a ^ b;
    }
    difference == 0
}
