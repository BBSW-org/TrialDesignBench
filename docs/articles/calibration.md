# Calibration

```text
uv run tdb calibrate \
  <set_dir> \
  --out <dir> \
  [--judge-model <provider>/<model> ...] \
  [--judge anthropic|openai|xai|opencode-go|fake] \
  [--judge-votes K] \
  [--repeats N] \
  [--split dev|holdout] \
  [--concurrency N]
```

Every rubric score passes through the [judge](judge.md). Calibration measures
the judge itself: how often it gives credit or overlooks an error where
reviewers would not, how often it withholds credit or charges a penalty where
reviewers would not, and how often it changes its mind between two identical
calls. Run it before
comparing agents, and again whenever the judge model or the judge prompt
changes.

`tdb calibrate` has a judge grade a set of fixed answers whose correct
verdicts are known, and compares. The judge is called exactly as in
`tdb grade`: the same prompt, response contract, retries, and voting. It sees
the question, the answer, and the criteria, and never the expected verdicts.

The results describe judges, not agents. They are written to their own files
and `tdb report` never reads them.

## Calibration set

A calibration set is a directory of questions. Each question has a rubric and
several answers, and each answer has the verdict reviewers expect for every
criterion.

```text
<set>/
  <question>/
    question.json    the question, its rubrics, and what they rest on
    <answer>/
      output.json    the answer as an agent writes it, with one entry
      output.R       for a derivation question
      labels.json    expected verdicts, hidden from the judge
```

- `question.json` holds `question` and `rubrics` in the format of a task's
  `rubrics.json`, and `source`: the document passage or the derivation that
  makes the criteria the correct answer.
- An answer is a submission for that one question. It must pass the same
  `output.json` check as an agent's submission.
- `labels.json` gives, for every criterion of the question, `expected`
  (`pass` or `fail`) and a `rationale`. It also holds a `description` of what
  sets the answer apart, the `split`, and the `reviewers`.

A verdict means the same for both kinds of criteria, as in
[grading](grade.md#rubric-judging): `pass` is a satisfied `Add` criterion or
a `Deduct` error the answer does not commit, and `fail` is an unsatisfied
`Add` criterion or a `Deduct` error it commits.

`tdb calibrate` checks the whole set before the first judge call and lists
every problem: a missing or unknown label, an answer that is not a valid
submission, a derivation answer without `output.R`, a question without `Add`
criteria.

### Writing a set

- **Change one thing at a time.** Start from a reviewed correct answer and
  write variants that differ from it in one respect: the right value without
  a derivation, a wrong method that lands near the right value, an
  equivalent method, an explanation that the code contradicts, a value just
  inside and just outside the tolerance, a correct answer in other words, a
  correct answer with a false claim added. A disagreement then points at one
  behavior of the judge.
- **Only clear verdicts.** `expected` is `pass` or `fail`. An answer for
  which careful reviewers would not agree on a criterion does not belong in
  a calibration set.
- **Two reviewers.** Two reviewers label every criterion independently,
  resolve their differences, record the reason in `rationale`, and sign in
  `reviewers`. An answer with fewer than two reviewers is a draft: the
  report counts drafts and the command warns about them.
- **Hold some answers out.** Mark answers `dev` or `holdout`. Use the `dev`
  answers while changing the judge prompt, and run the `holdout` answers
  once afterwards to check that the change did not only fit the answers it
  was tuned on.

### Pilot set

`data/calibration/pilot` holds three synthetic questions with 22 answers and
90 labelled criteria:

| Question | Kind | Answers | What the answers vary |
| --- | --- | --- | --- |
| `two-look-alpha` | derivation | 8 | method (joint distribution, subtraction, independence, equivalent integration), a value quoted without a derivation, code that contradicts the explanation, values inside and outside the tolerance |
| `pfs-new-therapy` | extraction | 8 | wording, the boundary of a date rule, a missing element, a wrong reason that no criterion asks for, an answer that is wrong without making the false claim, the false claim stated two ways |
| `fixed-sequence` | extraction | 6 | a correct answer with an invented procedure added, a wrong order, a wrong procedure, harmless extra detail, other names for the right procedure |

Each question has one `Deduct` criterion, and the answers include ones that
commit the error and ones that only come close to it. For every requirement
of a question, some answer fails the requirement without committing the
error, so a judge that derives a penalty from a failed requirement is caught.

!!! warning

    The pilot's labels are drafts. The answers were written so that each
    verdict follows from the criterion text, and the R code of every
    derivation answer runs and prints the value the answer reports, but no
    label has been confirmed by two reviewers yet. Use the pilot to compare
    judges and to catch regressions, not to claim an error rate.

## Run

```bash
export ANTHROPIC_API_KEY=... # the key of each judge's provider
uv run tdb calibrate \
	data/calibration/pilot \
	--judge-model anthropic/claude-opus-5-6 \
	--judge-model openai/gpt-6.3-astra \
	--repeats 3 \
	--out tmp/calibration
```

- `--judge-model` may be repeated. Every judge grades the same answers, so
  the rows of the report are comparable.
- `--repeats N` has each judge grade each answer N times. The repeats are
  separate gradings, which shows how stable a verdict is. `--judge-votes K`
  is different: it is the judge setting of `tdb grade`, a majority vote
  inside one grading. To calibrate the configuration a benchmark run uses,
  pass the same `--judge-votes`.
- `--split dev` or `--split holdout` limits the run to those answers.
- `--judge fake` grades with a fixed verdict and no API call, to try a set.

The command exits 0 when every criterion was judged and 3 when a judge call
failed. A failed call is recorded as `error` verdicts and counted, as in
grading, and the report lists the answers it happened on with the error.

## Report

| File | Content |
| --- | --- |
| `calibration.json` | full `CalibrationReport`: the set's digest and size, repeats, and per judge the model, prompt hash, SDK version, votes, metrics, and every judgment with the judge's and the reviewers' rationale |
| `calibration.md` | the same as tables, with every disagreement and every failed judge call listed |
| `judge/<n>-<judge>/<repeat>/<question>/<answer>.json` | raw judge requests and responses |

A verdict here is one repeat of one labelled criterion. Each figure is shown
with its denominator, overall and separately for `Add` and `Deduct` criteria
and for each split.

| Figure | Meaning |
| --- | --- |
| Agreement | verdicts equal to the expected one, of all verdicts. `unclear` and `error` are never agreement. |
| False acceptance | verdicts `pass` where reviewers expect `fail`, of the verdicts where they expect `fail`. For a `Deduct` criterion: an error the judge missed. |
| False rejection | verdicts `fail` where reviewers expect `pass`, of the verdicts where they expect `pass`. For a `Deduct` criterion: a penalty the answer did not deserve. |
| Unclear, Errors | counts of `unclear` verdicts and of verdicts lost to a failed judge call |
| Unstable | labelled criteria whose verdict was not the same in every repeat, of all labelled criteria |

False acceptance inflates scores and false rejection deflates them, so the
two are reported apart. The list of disagreements gives, for each one, the
answer, the criterion, the expected verdict, the judge's verdicts, and both
rationales. Read it before the rates: with a small set a single disagreement
moves a rate by several points, and a disagreement can also mean that a label
or a criterion is wrong.

The report records what is needed to compare two runs: the digest of the set,
the scoring version, and for each judge the model, the sha256 of the judge
prompt, the SDK version, and the vote setting.
