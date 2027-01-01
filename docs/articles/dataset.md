# Dataset

Curated reviewer submissions (`data/json/*.json`) are imported into a
canonical, versioned dataset that every later stage reads.

## Import

```bash
uv run tdb dataset import \
	data/json/*.json \
	--out tmp/dataset \
	--documents path/to/documents \
	--dataset-version 1.0.0
```

- **One task per trial.** The task id is a filesystem- and registry-safe slug
  of `trial_id`: `10.1200_jco-24-01818` becomes `10-1200-jco-24-01818`. A
  leading URL scheme and `doi.org/` are dropped, so
  `doi.org/10.1056/nejmoa2505669` becomes `10-1056-nejmoa2505669`. The
  original `trial_id` is kept in `task.json`.
- **Submission selection.** With several submissions for one trial, the latest
  `submittedAt` wins. Pass `--username` to pick one reviewer's submission
  instead. The choice (`latest` or `username`), the number of candidates, and
  the intake file's sha256 are recorded.
- **Documents.** `--documents DIR` looks for `<task_id>.md`, `<trial_id>.md`
  (with `/` replaced by `_`), or `<intake file stem>.md`. A task without a
  document is imported with `document: null`.
- **Figures.** Figures the document links to as `./images/<file>` (the Mathpix
  export format, in Markdown or `\includegraphics` form) are read from
  `images/` beside the document and copied into the task. Only linked files are
  copied, so documents in one directory can share `images/`. Remote image links
  are left as they are: the agent is offline and cannot open them.
- **Exposure.** `--publicly-indexed/--not-publicly-indexed` records whether the
  source documents are publicly indexed (journal supplement, registry), so
  reports can split results by training-data exposure. The default is unknown.

## Layout

```text
<dataset_dir>/
  dataset.json      schema_version, dataset_version, per-task digests, digest
  <task_id>/
    task.json       TaskRecord: trial id, source submission, document ref,
                    agent-visible question skeleton
    document.md     Protocol/SAP text (Mathpix Markdown)
    images/         Figures linked in document.md, when it has any
    rubrics.json    Hidden RubricSet: questions + criteria per dimension
```

`rubrics.json` is the only file with rubric text. It is copied into each
Harbor task's `tests/` directory, which runs in a separate verifier container
the agent never sees.

Criteria get stable ids of the form `<question>/<dimension>/<n>`, for example
`P-004/inputs-used/2`. Extraction questions use the dimension slug `answer`.

## Check

```bash
uv run tdb dataset check tmp/dataset
```

The check fails (non-zero exit) when a task has no source document, a document
does not match its recorded sha256, a linked figure is missing, a file was
changed after import (digest mismatch), question ids differ between `task.json`
and `rubrics.json`, a criterion has a `scoring` value other than `Add` or
`Deduct`, or a question has no `Add` criteria.

## Attach a document later

```bash
uv run tdb dataset attach-document \
	tmp/dataset \
	10-1200-jco-24-01818 \
	sap.md \
	--source "Mathpix conversion of the JCO protocol supplement"
```

This writes `document.md`, replaces the task's `images/` with the linked
figures found in `images/` beside the new document, updates `task.json`, and
refreshes every digest.

## Rubric scoring values

A criterion's `scoring` value is one of two kinds:

| `scoring` | Kind | The criterion describes | Effect on the question score |
| --- | --- | --- | --- |
| `Add` | requirement | something a correct answer contains | its weight is earned when the answer satisfies it |
| `Deduct` | penalty | a specific error, such as a false claim or a wrong method | its weight is taken off when the answer commits it |

The import fails on any other value, and on a question without an `Add`
criterion: penalties alone leave nothing to earn, so the question could not
be scored. A dataset therefore holds no criterion that a score ignores. The
scoring rules are in [Grade](grade.md#scoring-scoring_version-2).

A `Deduct` criterion works when it:

- **Names one specific error an answer can commit**, as a statement about the
  answer: "Identifies a secondary outcome as primary or co-primary".
- **Is not the negation of a requirement or a catch-all.** An answer that
  misses a requirement has already lost that credit, so "Does not state the
  primary endpoint" or "Describes any other procedure" charges the same
  mistake twice. Keep what a correct answer contains in `Add` criteria.
- **Can be judged from the answer and the rubric.** The judge does not see the
  source document. "Invents a procedure not present in the SAP" is judged
  against what the `Add` criteria of the question say the document contains,
  so those have to say it.
- **Has the importance of the harm the error does**, not of the topic.
