import pytest

from app.submissions import intake
from app.services import room_runs


def test_extract_way_id_accepts_solution_and_way_urls():
    uid = "71bae3e0-e06d-413e-a0c7-f8878612af28"
    assert intake.extract_way_id(f"https://www.kell.org.in/solution/{uid}") == uid
    assert intake.extract_way_id(f"https://www.kell.org.in/way/{uid}") == uid
    assert intake.extract_way_id(f"https://kell.org.in/proc/{uid}") == uid

    loc = intake.classify_locator(f"https://www.kell.org.in/solution/{uid}", "step 2b")
    assert loc == {"type": "procedure", "value": f"https://kell.org.in/way/{uid}"}


def test_intake_preserves_step_check_and_harness():
    sub = intake.parse(
        {
            "goal": "Generate a Comprehensive Test Suite",
            "description": "Tests",
            "steps": [
                {
                    "kind": "automated",
                    "title": "Execute Suite",
                    "prompt": "Run tsg_verify_and_rtm.py with CLI flags",
                    "harness": "pi",
                    "locator": "https://drive.google.com/file/d/1Aq-apq2Dy8jji6eyzhIBSlHtYhYh3TaW/view?usp=sharing",
                    "check": "$.harness_errors == 0",
                }
            ],
        }
    )
    assert sub.steps[0].harness == "pi"
    assert sub.steps[0].check == "$.harness_errors == 0"


class _FakePool:
    def __init__(self, steps):
        self._steps = steps

    async def fetchval(self, query, *args):
        return None

    async def fetchrow(self, query, *args):
        if "goal_submissions" in query:
            return {"goal_name": "Generate a Comprehensive Test Suite"}
        return None

    async def fetch(self, query, *args):
        if "goal_submission_steps" in query:
            return self._steps
        return []


@pytest.mark.asyncio
async def test_kernel_document_preserves_pi_harness_solution_subway_and_check():
    uid = "71bae3e0-e06d-413e-a0c7-f8878612af28"
    fake_steps = [
        {
            "step_order": 1,
            "step_coord": "2b",
            "sweep": None,
            "model_name": None,
            "harness": None,
            "check_expr": None,
            "kind": "automated",
            "title": "Reconstruct a Working Execution Environment",
            "description": "",
            "prompt": "Reconstruct env",
            "locator": {"type": "url", "value": f"https://www.kell.org.in/solution/{uid}"},
            "inputs": None,
            "produces": None,
        },
        {
            "step_order": 2,
            "step_coord": "6",
            "sweep": None,
            "model_name": None,
            "harness": "pi",
            "check_expr": "$.harness_errors == 0",
            "kind": "automated",
            "title": "Execute Suite and Bounded Repair",
            "description": "",
            "prompt": "Run python tsg_verify_and_rtm.py --repo /work/repo_full",
            "locator": {
                "type": "url",
                "value": "https://drive.google.com/file/d/1Aq-apq2Dy8jji6eyzhIBSlHtYhYh3TaW/view?usp=sharing",
            },
            "inputs": None,
            "produces": ["run_report_json"],
        },
        {
            "step_order": 3,
            "step_coord": "7",
            "sweep": None,
            "model_name": None,
            "harness": None,
            "check_expr": "$.verdict == 'NOT_GUILTY'",
            "kind": "automated",
            "title": "Plain Hosted Python Script",
            "description": "",
            "prompt": "Execute the hosted python script",
            "locator": {
                "type": "url",
                "value": "https://drive.google.com/uc?export=download&id=1mnrvmbnM4WVK6XSdBbktYNTvNlunZGz4",
            },
            "inputs": None,
            "produces": None,
        },
    ]
    doc = await room_runs._kernel_document(
        _FakePool(fake_steps),
        submission_id="37979219-756f-49a7-b563-2aad11e3e15a",
        parent="01a2837d-4da3-7144-bbc7-ef565810e2a6",
    )
    # 1. /solution/<id> compiled as [procedure][https://kell.org.in/way/<id>]
    assert f"2b. [Reconstruct a Working Execution Environment][procedure][https://kell.org.in/way/{uid}]" in doc
    # 2. [model][auto][pi] with Drive script locator stayed [model] with `- harness: pi` (NOT [python]!)
    assert "6. [Execute Suite and Bounded Repair][model][" in doc
    assert "   - harness: pi" in doc
    assert '   - assert: "$.harness_errors == 0"' in doc
    # 3. Unharnessed Drive script still compiles as [python] AND emits `- assert:`
    assert "7. [Plain Hosted Python Script][python][https://drive.usercontent.google.com/download?id=1mnrvmbnM4WVK6XSdBbktYNTvNlunZGz4" in doc
    assert "   - assert: \"$.verdict == 'NOT_GUILTY'\"" in doc


@pytest.mark.asyncio
async def test_kernel_document_explicit_procedure_input_bindings_and_missing_child_guard(monkeypatch):
    uid = "71bae3e0-e06d-413e-a0c7-f8878612af28"

    async def _fake_resolve_child(pool, ref):
        return uid

    async def _fake_child_inputs(pool, submission_id):
        return [
            {"key": "source", "kind": "text", "required": True},
            {"key": "target_mode", "kind": "text", "required": True},
            {"key": "host_constraints", "kind": "text", "required": True},
        ]

    monkeypatch.setattr(room_runs, "_resolve_child_submission_id", _fake_resolve_child)
    monkeypatch.setattr(room_runs, "inputs_needed", _fake_child_inputs)

    # Case A: explicit input_bindings on [procedure] step emits exact bindings only
    steps_explicit = [
        {
            "step_order": 1, "step_coord": "1", "sweep": None, "model_name": None, "harness": None,
            "check_expr": None, "input_bindings": None, "kind": "human", "title": "Intake",
            "description": "Repo", "prompt": "", "locator": None,
            "inputs": [{"key": "repo_link", "kind": "text", "required": True}], "produces": None,
        },
        {
            "step_order": 2, "step_coord": "2b", "sweep": None, "model_name": None, "harness": None,
            "check_expr": None,
            "input_bindings": {
                "source": "$.repo_link",
                "target_mode": '"test"',
                "host_constraints": '"linux/amd64, cpu_only"',
            },
            "kind": "automated", "title": "Reconstruct Env", "description": "", "prompt": "",
            "locator": {"type": "procedure", "value": f"https://kell.org.in/way/{uid}"},
            "inputs": None, "produces": None,
        },
    ]
    doc_explicit = await room_runs._kernel_document(
        _FakePool(steps_explicit),
        submission_id="30851e38-8ed8-4a0d-a3cd-0fa44bc77880",
        parent="01a2841b-a340-757d-8bd7-39e2ced32d43",
    )
    assert 'source: $.repo_link, target_mode: "\\"test\\"", host_constraints: "\\"linux/amd64, cpu_only\\""' in doc_explicit
    assert "$.source" not in doc_explicit

    # Case B: no explicit input_bindings -> unmapped child inputs are emitted as optional `$.key?` (never required)
    steps_unmapped = [steps_explicit[0], {**steps_explicit[1], "input_bindings": None}]
    doc_unmapped = await room_runs._kernel_document(
        _FakePool(steps_unmapped),
        submission_id="30851e38-8ed8-4a0d-a3cd-0fa44bc77880",
        parent="01a2841b-a340-757d-8bd7-39e2ced32d43",
    )
    assert "source: $.source?" in doc_unmapped
    assert "target_mode: $.target_mode?" in doc_unmapped
    assert "host_constraints: $.host_constraints?" in doc_unmapped

    # Case C: legacy double-encoded JSONB string (e.g. from pre-fix json.dumps + asyncpg codec)
    import json as _json
    double_encoded = _json.dumps(_json.dumps(steps_explicit[1]["input_bindings"]))
    steps_double = [steps_explicit[0], {**steps_explicit[1], "input_bindings": double_encoded}]
    doc_double = await room_runs._kernel_document(
        _FakePool(steps_double),
        submission_id="30851e38-8ed8-4a0d-a3cd-0fa44bc77880",
        parent="01a2841b-a340-757d-8bd7-39e2ced32d43",
    )
    assert 'source: $.repo_link, target_mode: "\\"test\\"", host_constraints: "\\"linux/amd64, cpu_only\\""' in doc_double
    assert "$.source" not in doc_double
