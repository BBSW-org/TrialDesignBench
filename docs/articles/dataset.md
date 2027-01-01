# Dataset

Use `tdb dataset import` to convert curated reviewer submissions
(`data/json/*.json`) into a canonical, versioned dataset that all downstream
stages read.

## Import

```bash
uv run tdb dataset import \
	data/json/*.json \
	--out tmp/dataset \
	--documents path/to/documents \
	--dataset-version 1.0.0
```

The importer applies these rules to each trial:

- Task IDs: each trial becomes one task whose ID is a slug of `trial_id` safe
  for filesystems and registries. For example, `10.1200_jco-24-01818` becomes
  `10-1200-jco-24-01818`. Any leading URL scheme and `doi.org/` prefix are
  stripped, so `doi.org/10.1056/nejmoa2505669` becomes
  `10-1056-nejmoa2505669`. The original `trial_id` stays in `task.json`.
- Submission selection: when multiple submissions exist for one trial, the
  latest `submittedAt` timestamp wins. Pass `--username` to select a specific
  reviewer's submission. The manifest records the selection rule (`latest` or
  `username`), candidate count, and intake file SHA-256 digest.
- Documents: `--documents DIR` looks for `<task_id>.md`, `<trial_id>.md`
  (with `/` replaced by `_`), or `<intake file stem>.md`. Tasks without a
  matching file are imported with `document: null`.
- Figures: any `./images/<file>` link in the document (Markdown or
  `\includegraphics` from Mathpix exports) is copied from the `images/`
  directory beside the document into the task. Only linked files are copied,
  allowing documents in the same directory to share one `images/` folder.
  Remote image URLs remain unchanged because offline agents cannot open them.
- Training data exposure: `--publicly-indexed` or `--not-publicly-indexed`
  records whether the source documents appear in a public index such as a
  journal supplement or registry, allowing reports to split results by
  exposure. The default is unknown.

## Layout

```text
<dataset_dir>/
  dataset.json      schema_version, dataset_version, task digests, dataset digest
  <task_id>/
    task.json       TaskRecord: trial ID, source submission, document reference,
                    agent-visible question skeleton
    document.md     Protocol or Statistical Analysis Plan (SAP) text (Mathpix Markdown)
    images/         Figures linked in document.md, if any
    rubrics.json    Hidden RubricSet: questions and criteria per dimension
```

`rubrics.json` is the only file containing rubric text. `tdb build` copies it
only into each Harbor task's `tests/` directory, which runs in a separate
verifier container outside the agent environment.

Each criterion receives a stable ID of the form `<question>/<dimension>/<n>`,
such as `P-004/inputs-used/2`. Extraction questions use the dimension slug
`answer`.

## Check

```bash
uv run tdb dataset check tmp/dataset
```

`tdb dataset check` exits with a nonzero status if any of the following occur:

- A task has no source document.
- A document's SHA-256 digest differs from its recorded value.
- A linked figure is missing.
- Any task file changed after import (digest mismatch).
- Question IDs differ between `task.json` and `rubrics.json`.
- A criterion has a `scoring` value other than `Add` or `Deduct`.
- A question has no `Add` criteria.

## Attach a document later

```bash
uv run tdb dataset attach-document \
	tmp/dataset \
	10-1200-jco-24-01818 \
	sap.md \
	--source "Mathpix conversion of the JCO protocol supplement"
```

This command writes `document.md`, replaces the task's `images/` directory with
the linked figures from `images/` beside the new document, updates `task.json`,
and refreshes all digests.

## Rubric scoring values

Each criterion sets `scoring` to one of two values:

| `scoring` | Kind | Description | Effect on question score |
| --- | --- | --- | --- |
| `Add` | Requirement | Element that a correct answer contains | Adds its weight when the answer satisfies it |
| `Deduct` | Penalty | Specific error, such as a false claim or wrong method | Subtracts its weight when the answer commits it |

`tdb dataset import` fails on any other `scoring` value and on any question
without an `Add` criterion, because penalties alone leave no credit to earn. As
a result, every criterion in a valid dataset contributes to scoring. For the
full formula, see [Grade](grade.md#scoring).

Write a `Deduct` criterion with these properties:

- Name one specific error that an answer can make, stated as a fact about the
  answer, for example "Identifies a secondary outcome as primary or
  co-primary."
- Avoid negating a requirement or writing a catchall rule. An answer that omits
  a requirement already loses that credit, so criteria such as "Does not state
  the primary endpoint" or "Describes any other procedure" penalize the same
  mistake twice. Put required elements in `Add` criteria.
- Make the error judgeable from the answer and the rubric alone. The judge does
  not receive the source document. A criterion like "Invents a procedure not
  present in the SAP" is judged against what the question's `Add` criteria say
  the document contains, so those `Add` criteria must state it.
- Set the importance weight based on the severity of the error rather than the
  broad topic.
