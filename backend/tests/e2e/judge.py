"""Slice 15.3 & 15.6 — Trajectory Evaluator, Tool Health Auditor, and Deliverable Provenance Judge."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.parse import urlparse


URL_RE = re.compile(r"https?://[^\s\)\]\}<>\"'`]+")


@dataclass
class AuditReport:
    ok: bool
    checks: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    def add_check(self, name: str, passed: bool, detail: str) -> None:
        self.checks.append({"name": name, "passed": passed, "detail": detail})
        if not passed:
            self.failures.append(f"{name}: {detail}")
            self.ok = False

    def add_warning(self, msg: str) -> None:
        self.warnings.append(msg)


def _display_text(val: Any) -> str:
    if isinstance(val, Mapping):
        if "display" in val and isinstance(val["display"], str):
            return val["display"]
        if "value" in val and isinstance(val["value"], str):
            return val["value"]
    return str(val or "")


def _extract_hosts(text: str) -> set[str]:
    hosts: set[str] = set()
    for raw in URL_RE.findall(text or ""):
        cleaned = raw.rstrip(".,;:!?")
        try:
            host = (urlparse(cleaned).hostname or "").lower().removeprefix("www.")
            if host:
                hosts.add(host)
        except ValueError:
            pass
    return hosts


def evaluate_run(
    snap: Mapping[str, Any],
    *,
    expect_html_key: str = "executive_deck_html",
    expect_tex_key: str = "",
    expect_audit_key: str = "rigor_audit_md",
    omitted_optional_keys: tuple[str, ...] = (),
    tool_step_keys: tuple[str, ...] = ("step_2a", "step_2b"),
    expect_sweep_key: str = "",
    expect_hitl_resumed: bool = False,
    hitl_was_resumed: bool = False,
) -> AuditReport:
    report = AuditReport(ok=True)
    status = str(snap.get("status") or snap.get("room_status") or "").upper()
    fields = snap.get("fields") or {}
    steps = snap.get("steps") or []

    # 1. Terminal kernel status
    report.add_check(
        "kernel_verified",
        status in ("VERIFIED", "DONE"),
        f"final status={status}, last_error={snap.get('last_error') or 'none'}",
    )

    # 2. All steps DONE
    not_done = [
        (s.get("coord") or s.get("id"), s.get("state") or s.get("status"))
        for s in steps
        if str(s.get("state") or s.get("status") or "").upper() != "DONE"
    ]
    report.add_check("all_steps_done", len(not_done) == 0, f"not_done={not_done}")

    # 3. Optional input hygiene (no empty-string pollution)
    for opt_key in omitted_optional_keys:
        present = opt_key in fields and _display_text(fields.get(opt_key)).strip() != ""
        polluted_empty = opt_key in fields and _display_text(fields.get(opt_key)).strip() == ""
        report.add_check(
            f"optional_hygiene:{opt_key}",
            not polluted_empty,
            f"present={present}, polluted_empty={polluted_empty}",
        )

    # 4. Tool health audit (fail loud on empty/rate-limited tool outputs!)
    upstream_hosts: set[str] = set()
    for tk in tool_step_keys:
        txt = _display_text(fields.get(tk))
        upstream_hosts |= _extract_hosts(txt)
        if not txt.strip() or "No web results found for:" in txt:
            report.add_warning(
                f"TOOL_HEALTH_WARNING ({tk}): production tool returned empty/fallback output ({txt[:100]!r})"
            )

    # 5. Sweep fan-out check
    if expect_sweep_key:
        sw = _display_text(fields.get(expect_sweep_key))
        has_items = "### Item 1" in sw and "### Item 2" in sw
        report.add_check(
            "sweep_fanout",
            has_items,
            f"{expect_sweep_key} len={len(sw)}, has_multiple_items={has_items}",
        )

    # 6. Mid-run HITL checkpoint check
    if expect_hitl_resumed:
        report.add_check(
            "hitl_pause_and_resume",
            hitl_was_resumed,
            f"mid-run SUSPENDED checkpoint intercepted & resumed={hitl_was_resumed}",
        )

    # 7. HTML deliverable integrity
    if expect_html_key:
        html_txt = _display_text(fields.get(expect_html_key))
        has_doc = "<!doctype html" in html_txt.lower() and "</html>" in html_txt.lower()
        has_nav = any(tok in html_txt.lower() for tok in ("next", "prev", "arrowright", "slide"))
        report.add_check(
            f"deliverable_html:{expect_html_key}",
            has_doc and len(html_txt) >= 1500,
            f"len={len(html_txt)}, valid_html={has_doc}, has_nav={has_nav}",
        )
        # Provenance check: compare cited hosts in HTML against upstream tool hosts
        html_hosts = _extract_hosts(html_txt)
        if html_hosts and upstream_hosts:
            overlap = html_hosts & upstream_hosts
            ratio = len(overlap) / max(1, len(html_hosts))
            if ratio < 0.5:
                report.add_warning(
                    f"PROVENANCE_LOW_OVERLAP ({expect_html_key}): {len(overlap)}/{len(html_hosts)} cited hosts match upstream tools"
                )

    # 8. LaTeX deliverable integrity (non-truncated)
    if expect_tex_key:
        tex_txt = _display_text(fields.get(expect_tex_key))
        has_begin = "\\documentclass" in tex_txt and "\\begin{document}" in tex_txt
        has_end = "\\end{document}" in tex_txt
        report.add_check(
            f"deliverable_tex:{expect_tex_key}",
            has_begin and has_end and len(tex_txt) >= 800,
            f"len={len(tex_txt)}, has_begin={has_begin}, has_end={has_end}",
        )

    # 9. Trailing audit check
    if expect_audit_key:
        aud = _display_text(fields.get(expect_audit_key))
        report.add_check(
            f"deliverable_audit:{expect_audit_key}",
            len(aud) >= 200,
            f"len={len(aud)}",
        )

    # 10. Anti-refusal check: ensure deliverables never claim inability to inspect fetched repos/links
    refusal_phrases = (
        "cannot browse repositories",
        "do not have access to the contents of the github repository",
        "cannot access the github repository",
    )
    all_deliv_text = " ".join(
        _display_text(fields.get(k))
        for k in (expect_html_key, expect_tex_key, expect_audit_key)
        if k
    ).lower()
    hit_refusal = [p for p in refusal_phrases if p in all_deliv_text]
    report.add_check(
        "no_repo_or_link_access_refusal",
        len(hit_refusal) == 0,
        f"refusal_phrases_found={hit_refusal}",
    )

    return report
