"""Slice 23 ("Mathlib for Ways"): offline unit tests for step_library.py."""
from __future__ import annotations

import asyncio

from app.submissions import step_library as sl


def test_subtyping_lattice_and_io_compatibility():
    assert sl.is_subtype("pdf", "document")
    assert sl.is_subtype("pdf", "file")
    assert sl.is_subtype("github_url", "url")
    assert sl.is_subtype("github_url", "text")
    assert not sl.is_subtype("csv", "pdf")

    # Contravariant inputs (step gives pdf -> candidate accepts document) & covariant outputs (candidate emits pdf -> step expects file)
    compat = sl.io_compatibility(["pdf"], ["file"], ["document"], ["pdf"])
    assert compat == 1.0

    # Incompatible outputs (step expects pdf, candidate emits csv)
    incompat = sl.io_compatibility(["url"], ["pdf"], ["url"], ["csv"])
    assert incompat < 0.5


def test_wilson_lower_bound_rewards_battle_tested_volume():
    one_of_one = sl.wilson_lower_bound(1, 1)
    forty_eight_of_fifty = sl.wilson_lower_bound(48, 50)
    assert forty_eight_of_fifty > one_of_one
    assert sl.wilson_lower_bound(0, 0) == 0.0


def test_exact_locator_and_title_matches():
    sig = sl.extract_signature(
        title="LaTeX Compiler & PDF Bundler",
        description="Compiles .tex sources into downloadable PDFs using pdflatex",
        steps=[{
            "title": "Compile LaTeX",
            "locator": "https://example.com/scripts/compile_latex.py",
            "inputs": [{"key": "source_tex", "kind": "text"}],
            "outputs": ["exam_guide_pdf"],
        }],
        pass_rate=0.96,
        verified_runs=42,
        price_paise=100,
    )
    cand = {
        "procedure_row_id": "11111111-2222-3333-4444-555555555555",
        "submission_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "yanked_at": None,
        **sig,
    }

    # Exact locator URL match
    hits = sl._score_candidate_list(
        query_title="Bundle final exam booklets",
        query_text="Run script to build PDFs",
        query_in_types=["latex"],
        query_out_types=["pdf"],
        query_tools=[],
        query_locators=[sl._locator_digest("https://example.com/scripts/compile_latex.py")],
        available_inputs=["exam_guide_tex"],
        step_outputs=["final_pdf"],
        candidates=[cand],
    )
    assert len(hits) == 1
    assert hits[0]["confidence"] == "exact"
    assert hits[0]["score"] == 1.0
    assert hits[0]["pinned_way_url"] == "https://kell.org.in/proc/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee@11111111"
    assert hits[0]["input_bindings"] == {"source_tex": "$.exam_guide_tex"}
    assert hits[0]["output_bindings"] == {"final_pdf": "exam_guide_pdf"}


def test_quality_gate_excludes_yanked_and_low_pass_rate():
    base = sl.extract_signature(
        title="Academic Course & PDF Crawler",
        description="Deep crawl university course links and PDFs into verified JSON corpus",
        steps=[{"title": "Crawl course links", "inputs": [{"key": "seed_urls", "kind": "url"}], "outputs": ["corpus_json"]}],
    )
    good = {
        **base,
        "procedure_row_id": "10000000-0000-0000-0000-000000000001",
        "submission_id": "20000000-0000-0000-0000-000000000001",
        "pass_rate": 0.95,
        "verified_runs": 20,
        "yanked_at": None,
    }
    yanked = {**good, "procedure_row_id": "10000000-0000-0000-0000-000000000002", "yanked_at": "2026-12-12T00:00:00Z"}
    flaky = {**good, "procedure_row_id": "10000000-0000-0000-0000-000000000003", "pass_rate": 0.40, "verified_runs": 10}

    hits = sl._score_candidate_list(
        query_title="Deep-crawl course links and exam PDFs",
        query_text="Crawl university course pages and extract PDFs into JSON corpus",
        query_in_types=["url"],
        query_out_types=["json"],
        query_tools=[],
        query_locators=[],
        available_inputs=["course_urls"],
        step_outputs=["academic_corpus_json"],
        candidates=[yanked, flaky, good],
    )
    assert len(hits) == 1
    assert hits[0]["procedure_row_id"] == good["procedure_row_id"]
    assert hits[0]["confidence"] in ("strong", "possible")
    assert hits[0]["input_bindings"] == {"seed_urls": "$.course_urls"}


def test_match_steps_skips_human_steps_and_detects_whole_way_duplicate():
    existing = sl.extract_signature(
        title="SEC 10-K Financial Ratio Analyzer",
        description="Extracts balance sheet and income statement ratios from SEC 10-K PDFs",
        steps=[{"title": "Parse 10-K PDF", "inputs": [{"key": "filing_pdf", "kind": "file", "accept": ".pdf"}], "outputs": ["ratios_json"]}],
        pass_rate=0.98,
        verified_runs=30,
    )

    class FakePool:
        async def fetch(self, sql, *args):
            return [{
                **existing,
                "procedure_row_id": "30000000-0000-0000-0000-000000000001",
                "submission_id": "40000000-0000-0000-0000-000000000001",
                "yanked_at": None,
            }]

    res = asyncio.run(sl.match_steps(
        FakePool(),
        title="SEC 10-K Financial Ratio Analyzer",
        description="Extracts balance sheet ratios from 10-K PDFs",
        steps=[
            {"coord": "1", "kind": "human", "title": "Upload SEC 10-K PDF", "inputs": [{"key": "filing_pdf", "kind": "file", "accept": ".pdf"}]},
            {"coord": "2", "kind": "automated", "title": "Parse 10-K PDF and compute ratios", "outputs": ["ratios_json"]},
        ],
    ))
    assert res["whole_way_match"] is not None
    assert "1" not in res["step_matches"]
    assert "2" in res["step_matches"]
