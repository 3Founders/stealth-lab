//! One address, two spellings.
//!
//! A document is normalized when it is published: `htn://human/approve` becomes `human:approve`, `tool://reg/x`
//! becomes `tool:reg/x`, `bb://sha256/<hex>` becomes `bb:sha256/<hex>`. The single-colon form is what the product
//! stores and shows, because it survives being pasted into Markdown without turning into a link.
//!
//! The kernel still speaks the older `scheme://` spelling everywhere below the parser — it is what the adapters
//! strip, what the clearinghouse routes on, and what the kernel itself emits into a workspace. Rather than teach
//! every one of those a second grammar, each entry point translates the modern spelling back to the legacy one here,
//! once. Both spellings therefore mean the same step, which is the property that matters: a document must not run
//! differently depending on which colon style its author used.
//!
//! The mapping is deliberately a prefix rewrite and nothing more. `goal:abc` has no host or path of its own, so
//! `goal://abc` keeps the id in the same place `goal://` always did; `mcp:https://host/p#tool` is `mcp+https://…`
//! with one character changed, which is exactly what the adapter already parses.

use std::borrow::Cow;

/// `(modern, legacy)` in the order they are tried. Every modern prefix is distinct, so order only matters for
/// readability.
const SPELLINGS: &[(&str, &str)] = &[
    // `human:` names the *step kind*, so the legacy form has the `/` that separates it from the action.
    ("human:", "htn://human/"),
    ("tool:", "tool://"),
    ("bb:", "bb://"),
    ("goal:", "goal://"),
    ("procedure:", "procedure://"),
    ("webmcp:", "webmcp://"),
    ("db:", "db://"),
    ("mcp:", "mcp+"),
    ("a2a:", "a2a+"),
    ("langserve:", "langserve+"),
];

/// Legacy spellings that are not simply a modern prefix plus a rest, so `modern` needs them named.
///
/// `a2a://host` is a whole-scheme form (the adapter's `card_url` takes the host), while `a2a+https://…` keeps the
/// inner scheme. Both mean "an A2A agent at this address", and both normalize to `a2a:<rest>`; `legacy` turns the
/// single-colon form into the `a2a+` spelling the adapter parses, so the two paths meet there.
const LEGACY_ALIASES: &[(&str, &str)] = &[("a2a://", "a2a:")];

/// The legacy `scheme://` spelling of `url`, when `url` uses the single-colon form. Anything else is returned
/// unchanged, borrowed, so a legacy document costs nothing.
pub fn legacy(url: &str) -> Cow<'_, str> {
    let trimmed = url.trim();
    // A single-colon `htn:human` is a spelling hand-edited documents use; it is the same human step as
    // `htn://human/…`, so it normalizes to the form every parser below already understands.
    if let Some(rest) = trimmed.strip_prefix("htn:human") {
        return Cow::Owned(format!("htn://human/{}", rest.trim_start_matches('/')));
    }
    for (modern, old) in SPELLINGS {
        if let Some(rest) = trimmed.strip_prefix(modern) {
            // `tool://x` also starts with `tool:`. The legacy spelling is never the modern one followed by a
            // slash, so a `//` here means the input is already legacy and must be left alone.
            if rest.starts_with("//") {
                continue;
            }
            // A `human:` with nothing after it is still a human step; `htn://human/` parses as one.
            return Cow::Owned(format!("{old}{rest}"));
        }
    }
    Cow::Borrowed(trimmed)
}

/// The single-colon spelling of `url`, for anything that has to *emit* an address rather than parse one.
///
/// Bare `htn://human` (no trailing slash, which is how a hand-written document often ends) is a human step and
/// becomes `human:`; `a2a://host` becomes `a2a:host`. Both are the symmetric counterparts of what `legacy` accepts,
/// which is the property that matters: a document must not change meaning when it is normalized and read back.
pub fn modern(url: &str) -> Cow<'_, str> {
    let trimmed = url.trim();
    // The one legacy spelling with no trailing separator of its own.
    if trimmed == "htn://human" {
        return Cow::Owned("human:".to_string());
    }
    // A single-colon `htn:` is a spelling that never existed as a scheme but does appear in hand-edited documents.
    // It is the same human step, so it normalizes the same way rather than falling through to `Http`.
    if let Some(rest) = trimmed.strip_prefix("htn:human") {
        return Cow::Owned(format!("human:{}", rest.trim_start_matches('/')));
    }
    for (old, modern) in LEGACY_ALIASES {
        if let Some(rest) = trimmed.strip_prefix(old) {
            return Cow::Owned(format!("{modern}{rest}"));
        }
    }
    for (modern, old) in SPELLINGS {
        if let Some(rest) = trimmed.strip_prefix(old) {
            if rest.starts_with('/') {
                continue;
            }
            return Cow::Owned(format!("{modern}{rest}"));
        }
    }
    Cow::Borrowed(trimmed)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_single_colon_form_maps_onto_the_legacy_one() {
        for (modern, legacy_form) in [
            ("human:approve", "htn://human/approve"),
            ("tool:reg-1/send_email", "tool://reg-1/send_email"),
            ("bb:sha256/abc", "bb://sha256/abc"),
            ("goal:goal-1", "goal://goal-1"),
            ("webmcp:https://shop.example/cart", "webmcp://https://shop.example/cart"),
            ("db:goals/goal-1", "db://goals/goal-1"),
            ("mcp:https://mcp.example/mcp#echo", "mcp+https://mcp.example/mcp#echo"),
            ("mcp:stdio://tally#create", "mcp+stdio://tally#create"),
            ("a2a:https://agent.example", "a2a+https://agent.example"),
        ] {
            assert_eq!(legacy(modern), legacy_form, "{modern}");
        }
    }

    #[test]
    fn a_legacy_url_is_unchanged_and_borrowed() {
        for url in [
            "htn://human/approve",
            "tool://reg-1/send_email",
            "bb://sha256/abc",
            "https://api.example/extract",
            "mcp+stdio://tally#create",
        ] {
            assert!(matches!(legacy(url), Cow::Borrowed(_)), "{url} was rewritten");
            assert_eq!(legacy(url), url);
        }
    }

    #[test]
    fn modern_is_the_inverse_for_every_legacy_spelling() {
        for (modern_form, legacy_form) in [
            ("human:approve", "htn://human/approve"),
            ("tool:reg-1/send_email", "tool://reg-1/send_email"),
            ("bb:sha256/abc", "bb://sha256/abc"),
            ("goal:g-1", "goal://g-1"),
            ("db:goals/g-1", "db://goals/g-1"),
            ("mcp:https://mcp.example#echo", "mcp+https://mcp.example#echo"),
            ("a2a:https://agent.example", "a2a+https://agent.example"),
        ] {
            assert_eq!(modern(legacy_form), modern_form, "{legacy_form}");
            assert_eq!(legacy(modern_form), legacy_form, "{modern_form}");
        }
    }

    #[test]
    fn an_ordinary_url_is_not_a_urn() {
        for url in ["https://api.example/x", "mailto:a@b.c", "ftp://x/y"] {
            assert_eq!(legacy(url), url);
            assert_eq!(modern(url), url);
        }
    }

    #[test]
    fn bare_human_and_whole_scheme_a2a_normalize_symmetrically() {
        // `revision.md` 1: a hand-written step often ends at the scheme (`htn://human`, no slash), and an A2A
        // address is written as a whole scheme (`a2a://host`) rather than the `a2a+` spelling the adapter parses.
        assert_eq!(modern("htn://human"), "human:");
        assert_eq!(legacy("human:"), "htn://human/");
        assert!(legacy("human:").starts_with("htn://human"));
        // The other spellings that mean the same step: single-colon `htn:`, with and without a path.
        assert_eq!(modern("htn:human"), "human:");
        assert_eq!(modern("htn:human/approve"), "human:approve");
        assert_eq!(modern("human:approve"), "human:approve");
        // And `legacy` maps the same single-colon form onto the spelling the parsers strip.
        assert_eq!(legacy("htn:human"), "htn://human/");
        assert_eq!(legacy("htn:human/approve"), "htn://human/approve");
        assert!(legacy("htn:human/approve").starts_with("htn://human"));

        assert_eq!(modern("a2a://agent.example/card"), "a2a:agent.example/card");
        assert_eq!(legacy("a2a:agent.example/card"), "a2a+agent.example/card");
        assert_eq!(modern("a2a+https://agent.example"), "a2a:https://agent.example");
        // Neither spelling grows a second pair of slashes on the way through.
        for url in ["a2a://agent.example", "a2a+https://agent.example", "a2a:agent.example"] {
            assert!(!legacy(url).contains("////"), "{url}");
            assert!(!modern(url).contains("////"), "{url}");
        }
    }
}
