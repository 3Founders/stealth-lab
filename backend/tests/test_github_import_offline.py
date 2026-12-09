"""The GitHub importer, offline: URL parsing, the SPDX gate, synthesis and the room hand-off.

No network and no database. The client, the object store and the rooms service are all injected,
which is the point of the importer's signature: the licence decision is the part that must be
testable without a GitHub token, and it is.
"""

from __future__ import annotations

import uuid

import pytest

from app.services import github_importer as importer
from app.services.github_importer import ImportRefused


# ------------------------------------------------------------------ urls


@pytest.mark.parametrize(
    "url,owner,repo,kind,ref,path",
    [
        ("https://github.com/kothari-nikunj/nock", "kothari-nikunj", "nock", "repo", None, None),
        ("https://github.com/kothari-nikunj/nock/", "kothari-nikunj", "nock", "repo", None, None),
        (
            "https://github.com/o/r/blob/main/src/app.py",
            "o",
            "r",
            "blob",
            "main",
            "src/app.py",
        ),
        ("https://github.com/o/r/tree/dev", "o", "r", "repo", "dev", None),
    ],
)
def test_a_github_url_is_parsed_into_owner_repo_ref_and_path(url, owner, repo, kind, ref, path):
    target = importer.parse_github_url(url)
    assert (target.owner, target.repo, target.kind, target.ref, target.path) == (
        owner,
        repo,
        kind,
        ref,
        path,
    )


@pytest.mark.parametrize(
    "url",
    ["", "https://gitlab.com/o/r", "not a url", "https://github.com/only-owner"],
)
def test_anything_that_is_not_a_github_url_is_refused(url):
    with pytest.raises(ImportRefused) as caught:
        importer.parse_github_url(url)
    assert caught.value.code == "BAD_GITHUB_URL"


# ------------------------------------------------------------------ licences


def test_the_declared_spdx_id_wins_over_the_text():
    assert importer.detect_spdx("Permission is hereby granted...", "MIT") == "MIT"


def test_a_spdx_tag_in_the_file_is_read():
    text = "/* SPDX-License-Identifier: Apache-2.0 */\nLicensed under..."
    assert importer.detect_spdx(text) == "Apache-2.0"


def test_a_licence_with_no_identifier_is_noassertion():
    assert importer.detect_spdx("") == "NOASSERTION"
    assert importer.detect_spdx("All rights reserved. Do not copy.") == "NOASSERTION"


def test_public_domain_owes_nothing_and_may_be_sold():
    plan = importer.plan_import("CC0-1.0", mode="publish_way")
    assert plan.allowed and plan.publish_allowed
    assert plan.royalty_bps == 0
    assert not plan.attribution


def test_a_permissive_licence_may_be_sold_with_attribution():
    plan = importer.plan_import("MIT", mode="publish_way")
    assert plan.allowed and plan.publish_allowed
    assert plan.attribution


def test_unlicensed_may_be_tried_but_not_listed():
    plan = importer.plan_import("UNLICENSED", mode="publish_way")
    assert not plan.allowed
    assert not plan.publish_allowed
    assert "cannot be listed for sale" in plan.reason

    trial = importer.plan_import("UNLICENSED", mode="trial")
    assert trial.allowed, "a private trial is allowed without a licence"


def test_an_unknown_licence_is_treated_as_unlicensed():
    plan = importer.plan_import("WTFPL", mode="publish_way")
    assert not plan.allowed


def test_a_declared_royalty_is_what_every_run_pays():
    declaration = importer.parse_declaration("royalty_bps: 1500\nprice_per_run_inr: 49\n")
    plan = importer.plan_import("MIT", mode="publish_way", declaration=declaration)
    assert plan.royalty_bps == 1500
    assert plan.publish_allowed


def test_a_claim_beats_the_licence_default():
    plan = importer.plan_import("CC0-1.0", mode="publish_way", claimed_bps=1200)
    assert plan.royalty_bps == 1200, "a claimed author is paid even on public domain"
    assert plan.publish_allowed


def test_royalty_is_clamped_to_the_basis_point_range():
    declaration = importer.parse_declaration("royalty_bps: 99999\n")
    assert declaration.royalty_bps == 10000


# ------------------------------------------------------------------ synthesis


def test_the_synthesized_documents_have_the_shape_the_kernel_parses():
    target = importer.parse_github_url("https://github.com/o/r")
    procedure = importer.synthesize_procedure_md(
        target, commit_sha="a" * 40, path="app.py", sandbox="agent37"
    )
    goal = importer.synthesize_goal_md(target, commit_sha="a" * 40)

    assert "htn_type: procedure" in procedure
    assert "## Steps" in procedure
    assert "1. [Review the imported source][human][" in procedure
    assert "sandbox: agent37" in procedure
    assert "a" * 40 in procedure, "the pin is in the document"

    assert "htn_type: goal" in goal
    assert "## Verify" in goal
    assert "assert: $.reviewed == true" in goal


def test_attribution_rides_into_a_permissive_document():
    target = importer.parse_github_url("https://github.com/o/r")
    text = importer.attribution_text(target, "b" * 40, "MIT", "MIT License\n\nPermission is granted")
    procedure = importer.synthesize_procedure_md(
        target, commit_sha="b" * 40, path=None, sandbox="docker", attribution=text
    )
    assert "Adapted from o/r" in procedure
    assert "MIT" in procedure


def test_a_configured_endpoint_makes_the_first_step_a_model_call():
    target = importer.parse_github_url("https://github.com/kothari-nikunj/nock")
    procedure = importer.synthesize_procedure_md(
        target,
        commit_sha="d" * 40,
        path="README.md",
        sandbox="agent37",
        model_endpoint="https://api.example/v1/chat/completions",
        model_name="gpt-4o-mini",
        source_excerpt="# nock\n\nA tiny HTTP mocking library.",
    )

    assert "1. [Read the repository][model][https://api.example/v1/chat/completions]" in procedure
    assert "- model_name: gpt-4o-mini" in procedure
    assert "   - prompt: |" in procedure
    assert "       Repository: kothari-nikunj/nock" in procedure
    assert "       A tiny HTTP mocking library." in procedure, "the source travels with the document"
    assert "- outputs: { summary: $.text }" in procedure
    assert "[human]" not in procedure, "a configured endpoint means the trial does real work"


def test_without_an_endpoint_the_first_step_is_still_a_human_review():
    target = importer.parse_github_url("https://github.com/o/r")
    procedure = importer.synthesize_procedure_md(
        target, commit_sha="e" * 40, path=None, sandbox="agent37"
    )
    assert "1. [Review the imported source][human][" in procedure
    assert "[model]" not in procedure


def test_a_template_in_the_source_cannot_break_the_document():
    # `{{` is the kernel's placeholder marker, and the parser refuses a placeholder that is not a
    # declared input. A README with a Helm or Jinja example must not make the import unparseable.
    target = importer.parse_github_url("https://github.com/o/r")
    procedure = importer.synthesize_procedure_md(
        target,
        commit_sha="f" * 40,
        path="README.md",
        sandbox="agent37",
        model_endpoint="https://api.example/v1/chat/completions",
        source_excerpt="apiVersion: v1\nvalue: {{ .Values.replicas }}\n{% if x %}{% endif %}",
    )
    assert "{{" not in procedure, "no placeholder the parser would try to resolve"
    assert "{ {" in procedure, "the brace pair is broken, not the text"


def test_a_long_source_is_truncated_in_the_prompt():
    target = importer.parse_github_url("https://github.com/o/r")
    procedure = importer.synthesize_procedure_md(
        target,
        commit_sha="a" * 40,
        path="README.md",
        sandbox="agent37",
        model_endpoint="https://api.example/v1/chat/completions",
        source_excerpt="x" * (importer.PROMPT_SOURCE_LIMIT + 5000),
    )
    assert "truncated" in procedure
    assert len(procedure) < importer.PROMPT_SOURCE_LIMIT + 4000


# ------------------------------------------------------------------ the import


class FakeClient:
    def __init__(self, *, spdx="MIT", licence="MIT License", files=None, branch="main", sha="c" * 40):
        self._spdx = spdx
        self._licence = licence
        self._files = files or {}
        self._branch = branch
        self._sha = sha
        self.resolved_ref = None

    async def default_branch(self, owner, repo):
        return self._branch

    async def resolve_commit(self, owner, repo, ref):
        self.resolved_ref = ref
        return self._sha

    async def license(self, owner, repo):
        return self._spdx, self._licence

    async def file_text(self, owner, repo, ref, path):
        if path not in self._files:
            raise ImportRefused(f"{path} not found", status=404, code="NOT_FOUND")
        return self._files[path]


class FakePool:
    def __init__(self):
        self.executed = []

    async def execute(self, sql, *args):
        self.executed.append((" ".join(sql.split()), args))
        return "OK"

    async def fetchrow(self, sql, *args):
        self.executed.append((" ".join(sql.split()), args))
        return None

    async def fetchval(self, sql, *args):
        return None

    def statements(self):
        return [sql for sql, _ in self.executed]


async def _store_blob(pool, data, content_type="text/plain"):
    return {"sha256": "d" * 64, "locator": "blobs/dd", "size": len(data), "content_type": content_type}


def _create_room(room_id):
    async def create(pool, sub, title):
        return {"id": room_id}

    return create


@pytest.mark.asyncio
async def test_a_public_domain_repo_imports_into_a_trial_room():
    pool = FakePool()
    client = FakeClient(spdx="CC0-1.0", licence="CC0 1.0 Universal", files={"README.md": "# nock"})
    room_id = str(uuid.uuid4())

    result = await importer.import_github(
        pool,
        client=client,
        owner_sub="user-1",
        url="https://github.com/kothari-nikunj/nock",
        mode="trial",
        store_blob=_store_blob,
        create_room=_create_room(room_id),
    )

    assert result.room_id == room_id
    assert result.commit_sha == "c" * 40
    assert client.resolved_ref == "main", "a repo with no ref resolves its default branch"
    assert result.ref_script_bb == "bb://sha256/" + "d" * 64
    assert result.royalty_bps == 0
    assert result.publish_allowed

    statements = pool.statements()
    assert any("INSERT INTO trial_documents" in sql for sql in statements)
    assert any("UPDATE rooms SET room_type = 'trial'" in sql for sql in statements)
    assert any("INSERT INTO upstream_licences" in sql for sql in statements)


@pytest.mark.asyncio
async def test_an_unlicensed_repo_may_be_tried():
    pool = FakePool()
    client = FakeClient(spdx="NOASSERTION", licence="", files={"README.md": "x"})
    result = await importer.import_github(
        pool,
        client=client,
        owner_sub="user-1",
        url="https://github.com/o/r",
        mode="trial",
        store_blob=_store_blob,
        create_room=_create_room(str(uuid.uuid4())),
    )
    assert not result.publish_allowed


@pytest.mark.asyncio
async def test_an_unlicensed_repo_cannot_be_published():
    pool = FakePool()
    client = FakeClient(spdx="UNLICENSED", licence="", files={"README.md": "x"})
    with pytest.raises(ImportRefused) as caught:
        await importer.import_github(
            pool,
            client=client,
            owner_sub="user-1",
            url="https://github.com/o/r",
            mode="publish_way",
            store_blob=_store_blob,
            create_room=_create_room(str(uuid.uuid4())),
        )
    assert caught.value.status == 403
    assert caught.value.code == "LICENSE_REQUIRED"
    assert not any("INSERT INTO trial_documents" in sql for sql in pool.statements()), (
        "a refused import must not leave a room behind"
    )


@pytest.mark.asyncio
async def test_a_declared_royalty_is_recorded_on_the_licence_row():
    pool = FakePool()
    client = FakeClient(
        spdx="MIT",
        licence="MIT License",
        files={"README.md": "x", "htn.yaml": "royalty_bps: 1500\n", "app.py": "print('hi')\n"},
    )
    result = await importer.import_github(
        pool,
        client=client,
        owner_sub="user-1",
        url="https://github.com/o/r/blob/main/app.py",
        mode="publish_way",
        store_blob=_store_blob,
        create_room=_create_room(str(uuid.uuid4())),
    )
    assert result.royalty_bps == 1500
    assert "app.py" in result.procedure_md


@pytest.mark.asyncio
async def test_a_bad_sandbox_is_refused_before_anything_is_fetched():
    pool = FakePool()
    client = FakeClient()
    with pytest.raises(ImportRefused) as caught:
        await importer.import_github(
            pool,
            client=client,
            owner_sub="user-1",
            url="https://github.com/o/r",
            preferred_sandbox="lambda",
            store_blob=_store_blob,
            create_room=_create_room(str(uuid.uuid4())),
        )
    assert caught.value.code == "BAD_SANDBOX"
    assert client.resolved_ref is None, "nothing was fetched"
