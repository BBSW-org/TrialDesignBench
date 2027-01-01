from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.conftest import DEDUCT_INTAKE, FIXTURE_INTAKE, FIXTURE_TASK_ID
from trialdesignbench.dataset import (
    DatasetError,
    attach_document,
    check_dataset,
    import_intake,
    linked_figures,
    load_dataset,
    read_intake,
    select_submissions,
    task_id_from_trial_id,
)


@pytest.mark.parametrize(
    ("trial_id", "expected"),
    [
        ("10.1200_jco-24-01818", "10-1200-jco-24-01818"),
        ("doi.org/10.1056/nejmoa2505669", "10-1056-nejmoa2505669"),
        ("https://doi.org/10.1056/NEJMoa2505669", "10-1056-nejmoa2505669"),
        ("NCT02578680", "nct02578680"),
    ],
)
def test_task_id_slug(trial_id: str, expected: str) -> None:
    assert task_id_from_trial_id(trial_id) == expected


def test_import_round_trip(dataset_dir: Path) -> None:
    manifest, tasks = load_dataset(dataset_dir)
    assert [e.task_id for e in manifest.tasks] == [FIXTURE_TASK_ID]
    record, rubrics = tasks[0]
    source = json.loads(FIXTURE_INTAKE.read_text())
    prompts = source["comparison"]["prompts"]

    assert record.trial_id == source["trial_id"]
    assert record.source.username == source["username"]
    assert record.source.submitted_at == source["submittedAt"]
    assert record.source.selection == "latest"
    assert record.document is not None
    assert [q.id for q in record.questions] == [p["id"] for p in prompts]

    # Every curated criterion survives with its importance and scoring.
    for q, p in zip(rubrics.questions, prompts, strict=True):
        got = [(c.criterion, c.importance, c.scoring) for _, c in q.criteria()]
        want = [
            (c["criterion"], c["importance"], c["scoring"])
            for r in p["rubrics"]
            for c in r["criteria"]
        ]
        assert got == want
        assert [r.dimension for r in q.rubrics] == [
            r["dimension"] for r in p["rubrics"]
        ]

    # Skeleton mirrors extract_prompts.py from the intake tooling.
    derivation = next(
        q for q in record.questions if q.question_type == "derivation_required"
    )
    assert derivation.skeleton()["output"] == {
        "dimensions": {"inputs_used": None, "method": None, "calculated_value": None}
    }
    assert check_dataset(dataset_dir) == []


def test_task_json_has_no_rubric_text(dataset_dir: Path) -> None:
    task_json = (dataset_dir / FIXTURE_TASK_ID / "task.json").read_text()
    source = json.loads(FIXTURE_INTAKE.read_text())
    for p in source["comparison"]["prompts"]:
        for r in p["rubrics"]:
            for c in r["criteria"]:
                assert c["criterion"] not in task_json


def test_missing_document_fails_check(tmp_path: Path) -> None:
    out = tmp_path / "ds"
    manifest = import_intake([FIXTURE_INTAKE], out)
    assert not manifest.tasks[0].has_document
    problems = check_dataset(out)
    assert any("no source document" in p for p in problems)

    doc = tmp_path / "sap.md"
    doc.write_text("SAP text\n")
    attach_document(out, FIXTURE_TASK_ID, doc)
    assert check_dataset(out) == []


def test_check_detects_tampering(dataset_dir: Path) -> None:
    rubrics = dataset_dir / FIXTURE_TASK_ID / "rubrics.json"
    rubrics.write_text(rubrics.read_text().replace("Correctly", "Wrongly", 1))
    assert any("digest" in p for p in check_dataset(dataset_dir))


def test_latest_submission_wins_unless_username(tmp_path: Path) -> None:
    older = json.loads(FIXTURE_INTAKE.read_text())
    older["submittedAt"] = "2020-01-01T00:00:00+00:00"
    older["username"] = "someone_else"
    older_path = tmp_path / "older.json"
    older_path.write_text(json.dumps(older))
    subs = [read_intake(FIXTURE_INTAKE), read_intake(older_path)]

    chosen = select_submissions(subs)
    assert chosen[FIXTURE_TASK_ID][0].username == "JinchengZ"
    assert chosen[FIXTURE_TASK_ID][1] == 2

    chosen = select_submissions(subs, username="someone_else")
    assert chosen[FIXTURE_TASK_ID][0].path == older_path
    with pytest.raises(DatasetError, match="nobody"):
        select_submissions(subs, username="nobody")


def test_import_refuses_to_overwrite(dataset_dir: Path) -> None:
    with pytest.raises(DatasetError, match="not empty"):
        import_intake([FIXTURE_INTAKE], dataset_dir)


def test_invalid_intake_is_rejected(tmp_path: Path) -> None:
    bad = json.loads(FIXTURE_INTAKE.read_text())
    bad["comparison"]["prompts"][0]["question_type"] = "free_text"
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(DatasetError, match="question_type"):
        import_intake([path], tmp_path / "out")


def _criterion(intake: dict[str, object]) -> dict[str, str]:
    prompts = intake["comparison"]["prompts"]  # type: ignore[index]
    criterion: dict[str, str] = prompts[0]["rubrics"][0]["criteria"][0]
    return criterion


@pytest.mark.parametrize("scoring", ["Bonus", "deduct", "", None])
def test_unknown_scoring_kind_is_rejected_at_import(
    tmp_path: Path, scoring: str | None
) -> None:
    # A criterion the scorer has no rule for never reaches a benchmark run.
    bad = json.loads(FIXTURE_INTAKE.read_text())
    if scoring is None:
        del _criterion(bad)["scoring"]
    else:
        _criterion(bad)["scoring"] = scoring
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(DatasetError, match=r"prompts\[0\]: unsupported scoring"):
        import_intake([path], tmp_path / "out")


def test_question_without_a_requirement_is_rejected_at_import(tmp_path: Path) -> None:
    # Penalties alone leave nothing to earn: the question could not be scored
    # and its criteria would never be judged.
    bad = json.loads(FIXTURE_INTAKE.read_text())
    prompt = bad["comparison"]["prompts"][0]
    for rubric in prompt["rubrics"]:
        for criterion in rubric["criteria"]:
            criterion["scoring"] = "Deduct"
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(
        DatasetError, match=r"prompts\[0\]: question P-001 has no `Add`"
    ):
        import_intake([path], tmp_path / "out")
    prompt["rubrics"] = []
    path.write_text(json.dumps(bad))
    with pytest.raises(DatasetError, match="has no `Add` criteria"):
        import_intake([path], tmp_path / "out2")


def test_deduct_criteria_are_imported_as_penalties(tmp_path: Path) -> None:
    import_intake([DEDUCT_INTAKE], tmp_path / "kd")
    _, ((_, rubrics),) = load_dataset(tmp_path / "kd")
    kinds = [
        [c.scoring for _, c in q.criteria()].count("Deduct") for q in rubrics.questions
    ]
    assert kinds[:2] == [1, 1] and sum(kinds) == 2


def test_check_rejects_unknown_scoring_kind_and_deduct_only_question(
    dataset_dir: Path,
) -> None:
    path = dataset_dir / FIXTURE_TASK_ID / "rubrics.json"
    original = path.read_text()
    rubrics = json.loads(original)
    for criterion in rubrics["questions"][0]["rubrics"][0]["criteria"]:
        criterion["scoring"] = "Deduct"
    path.write_text(json.dumps(rubrics))
    assert any("P-001 has no `Add` criteria" in p for p in check_dataset(dataset_dir))
    path.write_text(original.replace('"scoring": "Add"', '"scoring": "Bonus"', 1))
    assert any("invalid RubricSet" in p for p in check_dataset(dataset_dir))


def test_all_curated_files_import(tmp_path: Path) -> None:
    files = sorted((FIXTURE_INTAKE.parent).glob("*.json"))
    manifest = import_intake(files, tmp_path / "all")
    assert len(manifest.tasks) == len(files)
    shutil.rmtree(tmp_path / "all")


def test_linked_figures() -> None:
    text = (
        "![](./images/a-1.jpg) ![Figure 2](images/b.PNG)\n"
        "\\includegraphics[alt={},max width=\\textwidth]{./images/c_2.jpg}\n"
        "\\includegraphics{./images/a-1.jpg}\n"
        "[page](#page-1) ![](https://cdn.example.org/images/d.jpg)\n"
        "![](./images/../../rubrics.png) ./images/not-a-link.jpg\n"
    )
    assert linked_figures(text) == ("a-1.jpg", "b.PNG", "c_2.jpg")


def test_figures_are_imported_checked_and_replaced(
    tmp_path: Path, documents_dir: Path
) -> None:
    doc = documents_dir / f"{FIXTURE_TASK_ID}.md"
    doc.write_text("Text\n\n![](./images/one.jpg)\n")
    out = tmp_path / "ds"

    import_intake([FIXTURE_INTAKE], out, documents_dir=documents_dir)
    assert any("images/one.jpg" in p for p in check_dataset(out))

    source = documents_dir / "images"
    source.mkdir()
    (source / "one.jpg").write_bytes(b"\xff\xd8one\r\n")
    (source / "unlinked.jpg").write_bytes(b"other trial")
    import_intake([FIXTURE_INTAKE], out, documents_dir=documents_dir, force=True)
    images = out / FIXTURE_TASK_ID / "images"
    assert [p.name for p in images.iterdir()] == ["one.jpg"]
    assert (images / "one.jpg").read_bytes() == b"\xff\xd8one\r\n"
    assert check_dataset(out) == []

    (images / "one.jpg").write_bytes(b"changed")
    assert any("digest" in p for p in check_dataset(out))

    # A new document replaces the old figures.
    new = tmp_path / "new.md"
    new.write_text("No figures\n")
    attach_document(out, FIXTURE_TASK_ID, new)
    assert not images.exists()
    assert check_dataset(out) == []


def test_reattach_document_in_place_keeps_figures(
    tmp_path: Path, documents_dir: Path
) -> None:
    (documents_dir / f"{FIXTURE_TASK_ID}.md").write_text("![](./images/one.jpg)\n")
    (documents_dir / "images").mkdir()
    (documents_dir / "images" / "one.jpg").write_bytes(b"one")
    out = tmp_path / "ds"
    import_intake([FIXTURE_INTAKE], out, documents_dir=documents_dir)
    attach_document(out, FIXTURE_TASK_ID, out / FIXTURE_TASK_ID / "document.md")
    assert check_dataset(out) == []
