//! `db://` — a workflow that lives in the host's own database.
//!
//! A published workflow is a file. A *stored* workflow is a row: the product already has a
//! `procedures` table and a `goals` table, and a person editing one in the product should not have
//! to export it to a CDN before it can run. `db://procedures/<id_or_slug>` and
//! `db://goals/<id_or_slug>` are that row, named the way a URL names a file.
//!
//! ## Why a trait and not a query
//!
//! `htn-runtime-native` must not know SQL. It is the host, not the product: it compiles for a
//! desktop app that has no database at all. So the kernel-side host defines what it needs — *load
//! one document, for this caller* — and the server implements it over whatever schema the product
//! actually has. That is also what keeps the kernel's `db://` resolution honest: the isolation rule
//! lives in the one implementation that can see `owner_id`, `tenant_id` and `visibility`.
//!
//! ## Isolation
//!
//! [`HypertextStore::load`] takes the caller. A store must return `None` — not an error that
//! distinguishes "exists but not yours" from "does not exist" — for a document the caller may not
//! read. A workflow that can probe another tenant's ids is an enumeration oracle.

use async_trait::async_trait;
use htn_core::parser::HypertextKind;

use crate::HalError;

/// The URL scheme.
pub const PREFIX: &str = "db://";

/// Which table a `db://` URL names.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum DbKind {
    Procedure,
    Goal,
}

impl DbKind {
    pub fn segment(self) -> &'static str {
        match self {
            DbKind::Procedure => "procedures",
            DbKind::Goal => "goals",
        }
    }

    pub fn parse(segment: &str) -> Option<Self> {
        match segment.trim().to_ascii_lowercase().as_str() {
            "procedures" | "procedure" => Some(DbKind::Procedure),
            "goals" | "goal" => Some(DbKind::Goal),
            _ => None,
        }
    }

    pub fn kind(self) -> HypertextKind {
        match self {
            DbKind::Procedure => HypertextKind::Procedure,
            DbKind::Goal => HypertextKind::Goal,
        }
    }
}

/// One stored document, as the host read it.
#[derive(Clone, Debug)]
pub struct StoredHypertext {
    pub kind: DbKind,
    /// The row's id, as the database spells it.
    pub id: String,
    /// The document itself: the same Markdown a `.procedure.md` would contain.
    pub body: String,
    /// What the child run records as its `procedure_ref`, e.g. `db://procedures/<id>`.
    pub source: String,
    pub owner: Option<String>,
    pub visibility: String,
}

/// The host's database, as far as a workflow needs it.
#[async_trait]
pub trait HypertextStore: Send + Sync {
    /// Load one document for `caller`, or `None` when it does not exist **or the caller may not
    /// read it**. The two are deliberately indistinguishable.
    async fn load(
        &self,
        kind: DbKind,
        caller: &str,
        id_or_slug: &str,
    ) -> Result<Option<StoredHypertext>, String>;
}

/// Split `db://procedures/<id>` into its kind and its id.
///
/// The id is everything after the first slash, so a slug with a path in it still works. Query and
/// fragment are dropped: a stored document has no bytes to address.
pub fn parse(url: &str) -> Option<(DbKind, String)> {
    let url = htn_core::urn::legacy(url);
    let rest = url.trim().strip_prefix(PREFIX)?;
    let (segment, tail) = rest.split_once('/')?;
    let kind = DbKind::parse(segment)?;
    let id = tail
        .split(['?', '#'])
        .next()
        .unwrap_or("")
        .trim()
        .trim_end_matches('/');
    if id.is_empty() {
        return None;
    }
    Some((kind, id.to_string()))
}

/// The canonical URL for a stored document.
pub fn url_for(kind: DbKind, id: &str) -> String {
    format!("{PREFIX}{}/{}", kind.segment(), id)
}

/// True when a URL names a stored document.
pub fn is_db_url(url: &str) -> bool {
    htn_core::urn::legacy(url).trim_start().starts_with(PREFIX)
}

/// A store that holds nothing. The default for a host with no database, and what makes `db://` a
/// clear refusal rather than a silent network fetch.
pub struct EmptyStore;

#[async_trait]
impl HypertextStore for EmptyStore {
    async fn load(
        &self,
        _kind: DbKind,
        _caller: &str,
        _id_or_slug: &str,
    ) -> Result<Option<StoredHypertext>, String> {
        Ok(None)
    }
}

/// Parse a `db://` step URL, with the error a step should see when it is malformed.
pub fn parse_step(url: &str) -> Result<(DbKind, String), HalError> {
    parse(url).ok_or_else(|| {
        HalError::Protocol(format!(
            "`{url}` is not a stored document: use db://procedures/<id> or db://goals/<id>"
        ))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_db_url_names_its_table_and_its_row() {
        assert_eq!(
            parse("db://procedures/8f2c41ab-77d0-4e31-9c1a-1b2c3d4e5f60"),
            Some((
                DbKind::Procedure,
                "8f2c41ab-77d0-4e31-9c1a-1b2c3d4e5f60".to_string()
            ))
        );
        assert_eq!(
            parse("db://goals/vendor-invoice-payout.goal?v=2#verify"),
            Some((DbKind::Goal, "vendor-invoice-payout.goal".to_string()))
        );
        assert_eq!(
            parse("db://procedures/acme/invoice-fast"),
            Some((DbKind::Procedure, "acme/invoice-fast".to_string()))
        );
        assert_eq!(parse("db://procedures/"), None);
        assert_eq!(parse("db://agents/x"), None);
        assert_eq!(parse("https://example.com/x.proce"), None);
    }

    #[test]
    fn the_canonical_url_round_trips() {
        let url = url_for(DbKind::Goal, "abc");
        assert_eq!(url, "db://goals/abc");
        assert_eq!(parse(&url), Some((DbKind::Goal, "abc".to_string())));
        assert!(is_db_url(" db://procedures/x "));
        assert!(!is_db_url("https://example.com/x"));
    }
}
