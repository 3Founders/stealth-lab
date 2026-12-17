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
    assert "   - check: $.harness_errors == 0" in doc
    # 3. Unharnessed Drive script still compiles as [python] AND emits `- check:`
    assert "7. [Plain Hosted Python Script][python][https://drive.usercontent.google.com/download?id=1mnrvmbnM4WVK6XSdBbktYNTvNlunZGz4" in doc
    assert "   - check: $.verdict == 'NOT_GUILTY'" in doc
