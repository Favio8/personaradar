"""Permission, provenance and version regressions on PostgreSQL through the portal API."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.db.models_lab_directions import LabDirection, LabDirectionMaterial, LabMaterialFile
from app.services import lab_knowledge
from tests.test_member_library_checks import LibraryDriver, library  # noqa: F401

pytestmark = pytest.mark.integration


def material(driver: LibraryDriver, *, excerpt: str | None, other_direction: bool = False) -> int:
    with driver.factory() as session:
        direction = session.get(LabDirection, driver.direction)
        direction.owner_account_id = driver.accounts[0]
        if other_direction:
            direction = LabDirection(
                name="Other direction",
                name_key="other",
                description="Different scope",
                status="active",
            )
            session.add(direction)
            session.flush()
        row = LabDirectionMaterial(
            direction_id=direction.id,
            title="Experimental evidence",
            excerpt=excerpt,
            source_kind="manual",
            kind="report",
            processing_status="ready",
            ai_status="skipped",
            dedupe_key=str(uuid4()),
        )
        session.add(row)
        session.commit()
        return row.id


@pytest.fixture
def knowledge(library: LibraryDriver, monkeypatch: pytest.MonkeyPatch) -> LibraryDriver:  # noqa: F811
    library.config.lab_knowledge_enabled = True
    library.config.openai_api_key = SecretStr("knowledge-test-key")
    library.config.openai_model = "knowledge-test-model"
    monkeypatch.setattr(lab_knowledge, "get_settings", lambda: library.config)
    monkeypatch.setattr("app.api.routes.lab_knowledge.enqueue_lab_knowledge", lambda _: True)
    return library


def fake_model(monkeypatch: pytest.MonkeyPatch, *, fail: bool = False) -> None:
    def summarize(_: Any, question: str, evidence: list[dict[str, Any]]) -> dict[str, Any]:
        assert question and len(evidence) == 2
        return {
            "conclusions": [
                {
                    "text": "Results depend on the evaluated setting.",
                    "evidence_ids": ["invalid"] if fail else [row["id"] for row in evidence],
                }
            ],
            "open_questions": ["Can the result be reproduced?"],
        }

    monkeypatch.setattr(
        "app.services.llm_service.LlmService.synthesize_direction_knowledge", summarize
    )


def generate(driver: LibraryDriver, version_id: str) -> None:
    with driver.factory() as session:
        lab_knowledge.generate(session, version_id)


def test_review_publish_version_and_stale_source(
    knowledge: LibraryDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_model(monkeypatch)
    ids = [
        material(knowledge, excerpt="The experiment found gains on the first benchmark."),
        material(
            knowledge, excerpt="An independent experiment reported gains on the second benchmark."
        ),
    ]
    base = f"/lab-directions/{knowledge.direction}/knowledge-entries"
    payload = {
        "question": "When are gains observed?",
        "material_ids": ids,
        "request_key": str(uuid4()),
    }
    response = knowledge.member("POST", base, json=payload)
    assert response.status_code == 202, response.text
    assert knowledge.member("POST", base, json=payload).json() == response.json()
    assert knowledge.member("POST", base, person=1, json=payload).status_code == 403
    entry, version = response.json()["id"], response.json()["version_id"]
    detail = f"{base}/{entry}"
    version_path = f"{detail}/versions/{version}"
    assert knowledge.member("GET", detail, person=1).status_code == 404
    generate(knowledge, version)
    draft = knowledge.member("GET", detail).json()["version"]
    assert draft["status"] == "draft"
    assert "experiment" in draft["evidence"][0]["quote"]
    draft["content"]["conclusions"][0]["text"] = "Findings apply to two evaluated benchmarks."
    edit = knowledge.member(
        "PATCH", version_path, json={"revision": draft["revision"], "content": draft["content"]}
    )
    assert edit.status_code == 200, edit.text
    publish = {"revision": edit.json()["revision"]}
    with ThreadPoolExecutor(max_workers=2) as executor:
        posts = list(
            executor.map(
                lambda _: knowledge.member("POST", version_path + "/publish", json=publish),
                range(2),
            )
        )
    assert all(post.status_code == 200 for post in posts)
    assert (
        knowledge.member("GET", detail, person=1).json()["version"]["content"] == draft["content"]
    )
    with knowledge.factory() as session:
        session.get(LabDirectionMaterial, ids[0]).summary_zh = "New asynchronous summary"
        session.commit()
    assert knowledge.member("GET", detail, person=1).json()["version"]["status"] == "published"

    latest = knowledge.member(
        "POST", detail + "/versions", json={**payload, "request_key": str(uuid4())}
    )
    assert latest.status_code == 202, latest.text
    version_two = latest.json()["version_id"]
    generate(knowledge, version_two)
    assert knowledge.member("GET", detail, person=1).json()["version"]["number"] == 1
    next_revision = knowledge.member("GET", detail).json()["version"]["revision"]
    published = knowledge.member(
        "POST", f"{detail}/versions/{version_two}/publish", json={"revision": next_revision}
    )
    assert published.status_code == 200, published.text
    assert knowledge.member("GET", detail, person=1).json()["version"]["number"] == 2
    assert (
        knowledge.member("GET", f"{detail}?version_id={version}", person=1).json()["version"][
            "number"
        ]
        == 1
    )
    with knowledge.factory() as session:
        session.get(LabDirectionMaterial, ids[0]).removed_at = datetime.now(UTC)
        session.commit()
    stale = knowledge.member("GET", detail, person=1).json()["version"]
    assert stale["status"] == "stale" and "evidence" not in stale and "content" not in stale


def test_reject_missing_and_foreign_materials(
    knowledge: LibraryDriver,
) -> None:
    first = material(knowledge, excerpt="The experiment studied a public benchmark.")
    without_text = material(knowledge, excerpt=None)
    foreign = material(knowledge, excerpt="A different benchmark.", other_direction=True)
    base = f"/lab-directions/{knowledge.direction}/knowledge-entries"
    payload = {"question": "What did the benchmark show?", "request_key": str(uuid4())}
    for candidate, expected in [(without_text, 422), (foreign, 409)]:
        response = knowledge.member(
            "POST", base, json={**payload, "material_ids": [first, candidate]}
        )
        assert response.status_code == expected
    assert knowledge.member("GET", base).json()["items"] == []


def test_invalid_model_references_can_retry_and_transfer_owner(
    knowledge: LibraryDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [
        material(knowledge, excerpt="A simple benchmark found an improvement."),
        material(knowledge, excerpt="A harder benchmark found a smaller improvement."),
    ]
    base = f"/lab-directions/{knowledge.direction}/knowledge-entries"
    response = knowledge.member(
        "POST",
        base,
        json={
            "question": "Which benchmark showed improvement?",
            "material_ids": ids,
            "request_key": str(uuid4()),
        },
    )
    assert response.status_code == 202
    detail = f"{base}/{response.json()['id']}"
    version = response.json()["version_id"]
    fake_model(monkeypatch, fail=True)
    generate(knowledge, version)
    assert knowledge.member("GET", detail).json()["version"]["status"] == "failed"
    with knowledge.factory() as session:
        session.get(LabDirection, knowledge.direction).owner_account_id = knowledge.accounts[1]
        session.commit()
    assert knowledge.member("GET", detail).status_code == 404
    path = f"{detail}/versions/{version}/retry"
    assert knowledge.member("POST", path, json={"revision": 1}).status_code == 403
    assert knowledge.member("POST", path, person=1, json={"revision": 1}).status_code == 200
    fake_model(monkeypatch)
    generate(knowledge, version)
    assert knowledge.member("GET", detail, person=1).json()["version"]["status"] == "draft"


def test_revoked_owner_is_checked_again_before_model_submission(
    knowledge: LibraryDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [
        material(knowledge, excerpt="The experiment studied a public benchmark."),
        material(knowledge, excerpt="The comparison tracked the same outcome."),
    ]
    base = f"/lab-directions/{knowledge.direction}/knowledge-entries"
    response = knowledge.member(
        "POST",
        base,
        json={
            "question": "What changed on the benchmark?",
            "material_ids": ids,
            "request_key": str(uuid4()),
        },
    )
    assert response.status_code == 202
    submitted = []

    def revoke_then_guard(model: Any, _question: str, _evidence: Any) -> dict[str, Any]:
        with knowledge.factory() as session:
            session.get(LabDirection, knowledge.direction).owner_account_id = knowledge.accounts[1]
            session.commit()
        model._request_guard()
        submitted.append(True)
        return {}

    monkeypatch.setattr(
        "app.services.llm_service.LlmService.synthesize_direction_knowledge", revoke_then_guard
    )
    generate(knowledge, response.json()["version_id"])
    assert not submitted
    version = knowledge.member("GET", f"{base}/{response.json()['id']}", person=1).json()["version"]
    assert version["status"] == "failed" and not version["evidence"]


def test_stale_queued_generation_can_be_replaced(
    knowledge: LibraryDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    available = "An independent experiment ran on a public benchmark."
    ids = [material(knowledge, excerpt=available) for _ in range(3)]
    base = f"/lab-directions/{knowledge.direction}/knowledge-entries"
    payload = {
        "question": "What was measured?",
        "material_ids": ids[:2],
        "request_key": str(uuid4()),
    }
    original = knowledge.member("POST", base, json=payload)
    assert original.status_code == 202
    detail = f"{base}/{original.json()['id']}"
    with knowledge.factory() as session:
        session.get(LabDirectionMaterial, ids[0]).removed_at = datetime.now(UTC)
        session.commit()
    replacement = knowledge.member(
        "POST",
        detail + "/versions",
        json={**payload, "material_ids": ids[1:], "request_key": str(uuid4())},
    )
    assert replacement.status_code == 202, replacement.text
    fake_model(monkeypatch)
    generate(knowledge, original.json()["version_id"])
    generate(knowledge, replacement.json()["version_id"])
    latest = knowledge.member("GET", detail).json()
    assert latest["version"]["status"] == "draft" and latest["version"]["number"] == 2
    assert latest["versions"][1]["status"] == "failed"


def test_missing_pdf_with_live_material_hides_published_evidence(
    knowledge: LibraryDriver, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ids = [
        material(knowledge, excerpt="A previously saved abstract."),
        material(knowledge, excerpt="An independent comparison."),
    ]
    pdf = b"%PDF-test-evidence"
    path = tmp_path / "evidence.pdf"
    path.write_bytes(pdf)
    knowledge.config.lab_upload_dir = str(tmp_path)
    with knowledge.factory() as session:
        row = session.get(LabDirectionMaterial, ids[0])
        file = LabMaterialFile(
            material_id=row.id,
            direction_id=row.direction_id,
            sha256=hashlib.sha256(pdf).hexdigest(),
            size_bytes=len(pdf),
            mime="application/pdf",
            storage_key=path.name,
        )
        session.add(file)
        session.flush()
        row.source_kind, row.file_id = "pdf_upload", file.id
        session.commit()
    monkeypatch.setattr(
        lab_knowledge,
        "pdf_content",
        lambda _: ("A saved passage.", [{"locator": "PDF 1", "text": "A saved passage."}], 1),
    )
    fake_model(monkeypatch)
    base = f"/lab-directions/{knowledge.direction}/knowledge-entries"
    response = knowledge.member(
        "POST",
        base,
        json={
            "question": "What did the reports find?",
            "material_ids": ids,
            "request_key": str(uuid4()),
        },
    )
    assert response.status_code == 202, response.text
    entry_id, version_id = response.json().values()
    generate(knowledge, version_id)
    detail = f"{base}/{entry_id}"
    publish = knowledge.member(
        "POST", f"{detail}/versions/{version_id}/publish", json={"revision": 1}
    )
    assert publish.status_code == 200, publish.text
    path.unlink()
    stale = knowledge.member("GET", detail, person=1).json()["version"]
    assert stale["status"] == "stale" and "evidence" not in stale
