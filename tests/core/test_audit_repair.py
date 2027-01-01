"""The Markdown log gets every journaled message, whatever happened before."""

import threading
from hashlib import sha256
from pathlib import Path

import pytest
from rubber_ducky_protocol.models import ReviewResponse

import rubber_ducky.core.audit as audit_module
from rubber_ducky.adr.models import (
    AdrEvidenceReference,
    AdrRebuttal,
    AdrRebuttalInput,
    AdrReviewRequest,
    AdrStartInput,
)
from rubber_ducky.adr.service import AdrReviewService
from rubber_ducky.code.models import Rebuttal
from rubber_ducky.code.service import CodeReviewService
from rubber_ducky.core.audit import ArtifactConflict, AuditLog
from tests.adr.support import adr_markdown, evidence_json
from tests.core.test_service import make_request

REVISE = ReviewResponse(
    round=1,
    position="DISAGREE",
    verdict="REVISE",
    blocking_concerns=[{"id": "B1", "kind": "blocking", "text": "x"}],
)
REBUTTAL = Rebuttal(
    round=1,
    position="AGREE",
    blocking_responses=[{"concern_id": "B1", "disposition": "ACCEPT", "reason": "y"}],
    revised_diff="+y = 2",
    requesting="RE-REVIEW",
)


def log_of(workspace: Path) -> str:
    return (workspace / "rubber_ducky" / "AR-7-slug.md").read_text()


def journaled_only(workspace: Path) -> CodeReviewService:
    """A review whose process ended before the response reached the log."""

    service = CodeReviewService(workspace)
    service.start("t", "slug", make_request())
    service.store.append_event_once("t", "e1", REVISE, metadata={"model": "m1"})
    assert "## Review Response" not in log_of(workspace)
    return service


def test_status_adds_a_message_that_a_crash_left_out(tmp_path: Path) -> None:
    service = journaled_only(tmp_path)

    service.status("t")
    service.status("t")

    log = log_of(tmp_path)
    assert log.count("## Review Response — Round 1") == 1
    assert 'reviewer.model="m1"' in log


def test_the_next_message_comes_after_one_that_was_left_out(tmp_path: Path) -> None:
    service = journaled_only(tmp_path)

    service.submit("t", "e2", REBUTTAL)

    log = log_of(tmp_path)
    assert log.count("## Review Response") == log.count("## Rebuttal") == 1
    assert log.index("## Review Response") < log.index("## Rebuttal")


def test_status_adds_a_request_that_was_left_out(tmp_path: Path, monkeypatch) -> None:
    def end(*_args, **_kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(AuditLog, "append", end)
        with pytest.raises(KeyboardInterrupt):
            CodeReviewService(tmp_path).start("t", "slug", make_request())
    assert "## Review Request" not in log_of(tmp_path)

    CodeReviewService(tmp_path).status("t")

    assert log_of(tmp_path).count("## Review Request") == 1


def test_status_works_without_a_log(tmp_path: Path) -> None:
    service = journaled_only(tmp_path)
    (tmp_path / "rubber_ducky" / "AR-7-slug.md").unlink()

    assert service.status("t").responses == (REVISE,)


def test_many_readers_add_a_missing_message_once(tmp_path: Path) -> None:
    service = journaled_only(tmp_path)
    barrier = threading.Barrier(8)
    errors = []

    def read() -> None:
        barrier.wait()
        try:
            service._write_missing_audit("t")
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=read) for _ in range(8)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]

    assert errors == []
    assert log_of(tmp_path).count("## Review Response") == 1


def test_an_event_may_be_called_request(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("t", "slug", make_request())

    service.submit("t", "request", REVISE)
    service.submit("t", "request", REVISE)

    assert log_of(tmp_path).count("## Review Response") == 1


def test_adr_messages_that_were_left_out_keep_their_evidence(
    tmp_path: Path, monkeypatch
) -> None:
    def digest(text: str) -> str:
        return sha256(text.encode()).hexdigest()

    def reference(name: str, text: str) -> AdrEvidenceReference:
        return AdrEvidenceReference(
            schema_version="1.0",
            relative_path=f"ADR-108-adr-review/artifacts/{name}-evidence.json",
            sha256=digest(text),
        )

    first, second = adr_markdown(), adr_markdown(title="Decide again")
    first_evidence, second_evidence = evidence_json(first), evidence_json(second)
    start = AdrStartInput(
        request=AdrReviewRequest(
            task_id="ADR-108",
            title="T",
            proposed_solution="S",
            adr_markdown=first,
            adr_sha256=digest(first),
            repository_revision="abc123",
            evidence=reference("round-1-request", first_evidence),
        ),
        evidence_json=first_evidence,
    )
    rebuttal = AdrRebuttalInput(
        rebuttal=AdrRebuttal(
            round=1,
            position="AGREE",
            blocking_responses=REBUTTAL.blocking_responses,
            requesting="RE-REVIEW",
            revised_adr_markdown=second,
            revised_adr_sha256=digest(second),
            repository_revision="abc123",
            revised_evidence=reference("round-1-e2", second_evidence),
        ),
        evidence_json=second_evidence,
    )

    def run(workspace: Path, crash: bool) -> str:
        workspace.mkdir()
        service = AdrReviewService(workspace)

        def end(*_args, **_kwargs):
            raise KeyboardInterrupt

        for step in (
            lambda: service.start_with_evidence("t", "adr-review", start),
            lambda: service.submit("t", "e1", REVISE),
            lambda: service.submit_adr_rebuttal("t", "e2", rebuttal),
        ):
            if crash:
                with monkeypatch.context() as patch:
                    patch.setattr(AuditLog, "append_prepared", end)
                    with pytest.raises(KeyboardInterrupt):
                        step()
                service.status("t")
            else:
                step()
        return (workspace / "rubber_ducky" / "ADR-108-adr-review.md").read_text()

    whole = run(tmp_path / "whole", crash=False)
    assert whole.count("evidence.sha256=") == 2
    assert run(tmp_path / "repaired", crash=True) == whole


@pytest.mark.parametrize("links", [True, False])
def test_only_one_of_two_callers_creates_a_file(
    tmp_path: Path, monkeypatch, links: bool
) -> None:
    def refuse(*_args, **_kwargs):
        raise PermissionError("no hard links here")

    if not links:
        monkeypatch.setattr("os.link", refuse)
    for number in range(80):
        path = tmp_path / str(number)
        if links:
            path.touch()  # Left behind by a crash of an older version.
        barrier = threading.Barrier(2)
        created = []

        def create(content: bytes) -> None:
            barrier.wait()
            if audit_module._create_whole(path, content):
                created.append(content)

        threads = [threading.Thread(target=create, args=(c,)) for c in (b"a", b"bb")]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        assert created == [path.read_bytes()]


def test_a_file_without_a_lock_is_still_created(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("rubber_ducky.core.file_lock.fcntl", None)
    (tmp_path / "a").touch()

    assert audit_module._create_whole(tmp_path / "a", b"content")
    assert not audit_module._create_whole(tmp_path / "a", b"other")
    assert (tmp_path / "a").read_bytes() == b"content"
    with pytest.raises(ArtifactConflict):
        AuditLog.create(tmp_path, "T1", "slug").store_artifact("x", b"1")
        AuditLog.open(tmp_path, "T1", "slug").store_artifact("x", b"2")


def test_a_review_without_a_log_yet_gets_one(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.store.create_review("t", make_request(), audit_slug="slug")

    service.submit("t", "e1", REVISE)

    log = log_of(tmp_path)
    assert log.index("## Review Request") < log.index("## Review Response")


def test_a_log_that_was_removed_is_not_replaced_by_a_partial_one(
    tmp_path: Path,
) -> None:
    service = CodeReviewService(tmp_path)
    service.start("t", "slug", make_request())
    (tmp_path / "rubber_ducky" / "AR-7-slug.md").unlink()

    with pytest.raises(FileNotFoundError):
        service.submit("t", "e1", REVISE)


@pytest.mark.parametrize("old_id", ["review 1", "review/1", "-1", "é", "a" * 255 + ""])
def test_a_journal_with_an_id_that_0_6_0_stored_can_continue(
    tmp_path: Path, old_id: str
) -> None:
    service = CodeReviewService(tmp_path)
    service.start("t", "slug", make_request())
    service.store.append_event_once("t", old_id, REVISE)

    service.submit("t", "e2", REBUTTAL)
    service.status("t")

    log = log_of(tmp_path)
    assert log.count("## Review Response") == log.count("## Rebuttal") == 1
    assert service.store.load_history("t").events[0].event_id == old_id


def test_an_event_called_request_is_added_after_a_crash(tmp_path: Path) -> None:
    service = CodeReviewService(tmp_path)
    service.start("t", "slug", make_request())
    service.store.append_event_once("t", "request", REVISE)

    service.status("t")
    service.status("t")

    assert log_of(tmp_path).count("## Review Response") == 1


def test_a_message_that_was_cut_short_does_not_stop_the_review(tmp_path: Path) -> None:
    service = journaled_only(tmp_path)
    with (tmp_path / "rubber_ducky" / "AR-7-slug.md").open("ab") as log:
        log.write("## Review Response — Round 1\n**Pos".encode()[:20])

    service.submit("t", "e2", REBUTTAL)

    text = (tmp_path / "rubber_ducky" / "AR-7-slug.md").read_text(errors="replace")
    assert "\n## Review Response — Round 1\n" in text
    assert "\n## Rebuttal — Round 1\n" in text
