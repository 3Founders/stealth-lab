//! Signed subject tokens: the gateway's claim, made verifiable.
//!
//! The kernel has no user authentication of its own. Its model is "the gateway authenticated the
//! person; this server enforces what it is told" (docs/blinkit/slice01spec.md §4 contract 4). That
//! only holds if "what it is told" cannot be written by anyone else who can reach the port.
//!
//! `X-HTN-Internal-Token` proves that the caller *holds the deployment's secret*. That is one static
//! string, identical on both services, with no expiry and no audience: whoever reads it can act as
//! the gateway for any subject, for as long as they keep it. `X-HTN-Subject` on its own is not even
//! that — it is a bare claim.
//!
//! A signed subject token narrows both problems. The gateway mints a short-lived HS256 JWT naming
//! `sub`, `tenant`, `aud = "kell-kernel"` and an `exp` seconds away; the kernel verifies the
//! signature, the audience and the lifetime and reads the subject from the *verified claims*, not
//! from a header. A token is useless against another audience, useless after a minute, and cannot
//! be minted without the key. It is still a bearer credential (a replay inside its lifetime works),
//! which is why the window is short and `jti` is carried for a future replay cache — see
//! docs/blinkit/slice01spec.md §7 for the honest limit.
//!
//! Signature verification is not authorization. A valid token says *who*, never *which room*; the
//! caller still goes through `authorize`'s role check against the row.

use base64::Engine as _;
use hmac::{Hmac, Mac};
use sha2::Sha256;

/// The audience a kernel accepts. A token minted for anything else is refused, so a leaked gateway
/// token cannot be replayed against another service that shares the signing key.
pub const AUDIENCE: &str = "kell-kernel";

/// Longest lifetime a token may claim. The gateway mints 60s; this bounds a buggy or hostile issuer
/// that would otherwise mint a year-long credential with the same key.
const MAX_TTL_S: u64 = 600;

/// How far a clock may disagree with ours before a token is refused.
const CLOCK_SKEW_S: u64 = 60;

/// What a verified token says. Only fields the signature covers appear here.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SubjectClaims {
    pub subject: String,
    pub tenant: Option<String>,
}

fn b64_decode(segment: &str) -> Result<Vec<u8>, String> {
    base64::engine::general_purpose::URL_SAFE_NO_PAD
        .decode(segment.as_bytes())
        .map_err(|_| "the subject token is not base64url".to_string())
}

fn b64_encode(bytes: &[u8]) -> String {
    base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes)
}

/// Mint a token. The gateway has its own copy of this in Python (`api/room_canvas.py`); this one
/// exists so the kernel's tests can state the contract in the same language it verifies it in.
pub fn mint(key: &str, subject: &str, tenant: Option<&str>, issued_s: u64, ttl_s: u64) -> String {
    let header = br#"{"alg":"HS256","typ":"JWT"}"#;
    let payload = serde_json::json!({
        "sub": subject,
        "tenant": tenant,
        "aud": AUDIENCE,
        "iat": issued_s,
        "exp": issued_s.saturating_add(ttl_s),
        "jti": uuid::Uuid::new_v4().to_string(),
    });
    let signing_input = format!(
        "{}.{}",
        b64_encode(header),
        b64_encode(serde_json::to_string(&payload).unwrap_or_default().as_bytes())
    );
    let mut mac = Hmac::<Sha256>::new_from_slice(key.as_bytes()).expect("HMAC takes any key length");
    mac.update(signing_input.as_bytes());
    format!("{signing_input}.{}", b64_encode(&mac.finalize().into_bytes()))
}

/// Verify a token at `now_s`. Every failure is a refusal with a reason; nothing is inferred.
pub fn verify(key: &str, token: &str, now_s: u64) -> Result<SubjectClaims, String> {
    let mut parts = token.trim().split('.');
    let (Some(header), Some(payload), Some(signature), None) =
        (parts.next(), parts.next(), parts.next(), parts.next())
    else {
        return Err("the subject token is not a JWT".to_string());
    };

    // The algorithm is fixed by us, never read from the header: accepting `alg: none` or a
    // caller-chosen algorithm is the classic JWT failure (RFC 8725 §3.1).
    let header_bytes = b64_decode(header)?;
    let header_json: serde_json::Value =
        serde_json::from_slice(&header_bytes).map_err(|_| "the subject token header is not JSON".to_string())?;
    match header_json.get("alg").and_then(|value| value.as_str()) {
        Some("HS256") => {}
        _ => return Err("the subject token is not HS256".to_string()),
    }
    if let Some(typ) = header_json.get("typ").and_then(|value| value.as_str()) {
        if typ != "JWT" {
            return Err("the subject token is not a JWT".to_string());
        }
    }

    let presented = b64_decode(signature)?;
    let mut mac = Hmac::<Sha256>::new_from_slice(key.as_bytes()).expect("HMAC takes any key length");
    mac.update(format!("{header}.{payload}").as_bytes());
    // `verify_slice` is the constant-time comparison. A plain `==` here would leak the correct
    // signature one byte at a time to anyone who can time a few thousand requests.
    mac.verify_slice(&presented)
        .map_err(|_| "the subject token signature does not match".to_string())?;

    let claims: serde_json::Value = serde_json::from_slice(&b64_decode(payload)?)
        .map_err(|_| "the subject token payload is not JSON".to_string())?;
    let aud_ok = match claims.get("aud") {
        Some(serde_json::Value::String(aud)) => aud == AUDIENCE,
        Some(serde_json::Value::Array(auds)) => auds.iter().any(|aud| aud.as_str() == Some(AUDIENCE)),
        _ => false,
    };
    if !aud_ok {
        return Err(format!("the subject token is not for {AUDIENCE}"));
    }
    let exp = claims
        .get("exp")
        .and_then(serde_json::Value::as_u64)
        .ok_or_else(|| "the subject token has no expiry".to_string())?;
    if now_s > exp.saturating_add(CLOCK_SKEW_S) {
        return Err("the subject token has expired".to_string());
    }
    let iat = claims
        .get("iat")
        .and_then(serde_json::Value::as_u64)
        .ok_or_else(|| "the subject token has no issue time".to_string())?;
    if iat > now_s.saturating_add(CLOCK_SKEW_S) {
        return Err("the subject token is issued in the future".to_string());
    }
    if exp.saturating_sub(iat) > MAX_TTL_S {
        return Err("the subject token lives longer than a gateway token may".to_string());
    }
    let subject = claims
        .get("sub")
        .and_then(serde_json::Value::as_str)
        .map(str::trim)
        .filter(|subject| !subject.is_empty())
        .ok_or_else(|| "the subject token names no subject".to_string())?;
    let tenant = claims
        .get("tenant")
        .and_then(serde_json::Value::as_str)
        .map(str::trim)
        .filter(|tenant| !tenant.is_empty())
        .map(str::to_string);
    Ok(SubjectClaims { subject: subject.to_string(), tenant })
}

#[cfg(test)]
mod tests {
    use super::*;

    const KEY: &str = "a-shared-signing-key";

    #[test]
    fn a_token_the_gateway_mints_verifies() {
        let token = mint(KEY, "user:abc", Some("tenant-a"), 1_700_000_000, 60);
        let claims = verify(KEY, &token, 1_700_000_010).expect("the token verifies");
        assert_eq!(claims.subject, "user:abc");
        assert_eq!(claims.tenant.as_deref(), Some("tenant-a"));
    }

    #[test]
    fn the_wrong_key_is_refused() {
        let token = mint(KEY, "user:abc", None, 1_700_000_000, 60);
        assert!(verify("another-key", &token, 1_700_000_010).is_err());
    }

    #[test]
    fn tampering_with_the_payload_is_refused() {
        let token = mint(KEY, "user:abc", None, 1_700_000_000, 60);
        // Re-encode a payload naming somebody else and keep the old signature.
        let forged_payload = base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(
            br#"{"sub":"user:mallory","aud":"kell-kernel","iat":1700000000,"exp":1700000060}"#,
        );
        let parts: Vec<&str> = token.split('.').collect();
        let forged = format!("{}.{}.{}", parts[0], forged_payload, parts[2]);
        assert!(verify(KEY, &forged, 1_700_000_010).is_err());
    }

    #[test]
    fn an_expired_token_is_refused() {
        let token = mint(KEY, "user:abc", None, 1_700_000_000, 60);
        assert!(verify(KEY, &token, 1_700_000_200).is_err(), "more than the skew later");
    }

    #[test]
    fn a_token_for_another_audience_is_refused_even_when_signed() {
        // A token the same gateway minted for a different service must not open the kernel.
        let header = base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(br#"{"alg":"HS256","typ":"JWT"}"#);
        let payload = base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(
            br#"{"sub":"user:abc","aud":"kell-mcp","iat":1700000000,"exp":1700000060}"#,
        );
        let signing_input = format!("{header}.{payload}");
        let mut mac = Hmac::<Sha256>::new_from_slice(KEY.as_bytes()).unwrap();
        mac.update(signing_input.as_bytes());
        let signature = base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(mac.finalize().into_bytes());
        assert!(verify(KEY, &format!("{signing_input}.{signature}"), 1_700_000_010).is_err());
    }

    #[test]
    fn alg_none_is_refused() {
        let header = base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(br#"{"alg":"none","typ":"JWT"}"#);
        let payload = base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(
            br#"{"sub":"user:mallory","aud":"kell-kernel","iat":1700000000,"exp":1700000060}"#,
        );
        assert!(verify(KEY, &format!("{header}.{payload}."), 1_700_000_010).is_err());
    }

    #[test]
    fn a_token_that_lives_too_long_is_refused() {
        let token = mint(KEY, "user:abc", None, 1_700_000_000, 86_400);
        assert!(verify(KEY, &token, 1_700_000_010).is_err());
    }

    #[test]
    fn a_token_without_a_subject_is_refused() {
        let token = mint(KEY, "", None, 1_700_000_000, 60);
        assert!(verify(KEY, &token, 1_700_000_010).is_err());
    }
}
