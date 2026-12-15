"""Verify intake.parse preserves declared `outputs` names into `step.produces` for downstream `- sweep:` bindings."""
from __future__ import annotations

from app.submissions import intake


def test_intake_preserves_outputs_and_produces_for_sweep():
    sub = intake.parse({
        "goal": "Graphify Sweep Test",
        "description": "Test outputs preservation",
        "steps": [
            {"kind": "human", "title": "Intake", "description": "Enter repo", "outputs": "intake_package"},
            {
                "kind": "automated",
                "title": "Build clusters",
                "prompt": "Return JSON clusters",
                "outputs": "hot_clusters_json",
                "produces": "clusters.json",
            },
            {
                "kind": "automated",
                "title": "Sweep clusters",
                "prompt": "Audit {{item}}",
                "sweep": "$.hot_clusters_json.clusters",
                "outputs": "findings_a, findings_b",
            },
        ],
    })
    assert sub.steps[0].produces == ["intake_package"]
    assert sub.steps[1].produces == ["clusters.json", "hot_clusters_json"]
    assert sub.steps[2].produces == ["findings_a", "findings_b"]
    assert sub.steps[2].sweep == "$.hot_clusters_json.clusters"
