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

Every rubric score depends on the [judge](judge.md). Calibration measures a
judge directly: how often it awards credit or overlooks an error when reviewers
fail the criterion, how often it withholds credit or applies a penalty when
reviewers pass the criterion, and how often its verdicts change across
identical calls. Run calibration before comparing agents, and repeat it
whenever you change the judge model or judge prompt.

`tdb calibrate` runs a judge on fixed answers with known expected verdicts and
compares the outputs. It calls the judge through the same code path as
`tdb grade` (same prompt, response schema, retries, and voting), passing only
the question, answer, and criteria while withholding expected verdicts.

Calibration outputs describe judges only. `tdb calibrate` writes them to its
own output directory, and `tdb report` ignores them.

## Calibration set

A calibration set is a directory of questions. Each question contains a rubric
and several answers, and each answer contains the expected reviewer verdict for
every criterion.

```text
<set>/
  <question>/
    question.json    Question, rubrics, and source passage or derivation
    <answer>/
      output.json    Single-question answer in agent submission format
      output.R       Required for derivation questions
      labels.json    Expected verdicts, hidden from the judge
```

- `question.json` contains `question` and `rubrics` (matching a task's
  `rubrics.json`) plus `source` (the document passage or derivation justifying
  the criteria).
- Each answer directory represents a submission for one question and must pass
  the same `output.json` validation as an agent submission.
- `labels.json` records `expected` (`pass` or `fail`) and `rationale` for every
  criterion, along with a `description` of what distinguishes the answer, its
  `split`, and its `reviewers`.

Verdicts follow the same convention as [grading](grade.md#rubric-judging):
`pass` means an `Add` requirement is satisfied or a `Deduct` error is absent;
`fail` means an `Add` requirement is missed or a `Deduct` error is present.

`tdb calibrate` validates the entire calibration set before making API calls
and lists all issues, including missing or unknown labels, invalid submissions,
derivation answers missing `output.R`, and questions without `Add` criteria.

### Write a calibration set

Follow these guidelines when authoring calibration answers:

- Vary one property per answer. Start from a reviewed correct answer and create
  variants that change one detail at a time: the right value without a
  derivation, a wrong method that lands near the right value, an equivalent
  method, an explanation contradicting the code, values just inside and outside
  tolerance, a correct paraphrase, or a correct answer with a false claim
  added. Each disagreement then isolates one judge behavior.
- Include only clear cases. `expected` must be `pass` or `fail`. Omit cases
  where careful reviewers disagree on a criterion.
- Confirm labels with two reviewers. Two reviewers label every criterion
  independently, resolve disagreements, record the reasoning in `rationale`,
  and sign in `reviewers`. Answers with fewer than two reviewers are marked as
  drafts; `tdb calibrate` warns about them and reports the draft count.
- Separate `dev` and `holdout` splits. Tune judge prompt edits on `dev` answers
  and evaluate on `holdout` once afterward to verify that improvements
  generalize.

### Pilot set

`data/calibration/pilot` contains three synthetic questions with 24 answers and
97 labeled criteria:

| Question | Kind | Answers | Variations covered |
| --- | --- | --- | --- |
| `two-look-alpha` | Derivation | 8 | Method (joint distribution, subtraction, independence, equivalent integration), value quoted without derivation, code contradicting explanation, values inside and outside tolerance |
| `pfs-new-therapy` | Extraction | 9 | Wording, date rule boundary, assessment adequacy, missing element, wrong reason outside criteria, wrong answer without the false claim, false claim stated two ways |
| `fixed-sequence` | Extraction | 7 | Correct answer with an invented procedure added, wrong order, wrong procedure, harmless extra detail, alternative names for the right procedure, equivalent graphical representation |

Each question includes one `Deduct` criterion alongside answers that commit the
error and answers that only come close. For every requirement, at least one
answer fails the requirement without committing the penalty error, catching
judges that mistakenly infer a penalty from a failed requirement.

!!! warning

    Pilot labels are drafts. Each answer was constructed so that its verdicts
    follow from the criterion text, and every derivation answer's R script runs
    and prints its reported value, but two reviewers have not confirmed the
    labels. Use the pilot set to compare judges and detect regressions rather
    than to report an absolute error rate.

## Run

```bash
export ANTHROPIC_API_KEY=... # API key for each judge's provider
uv run tdb calibrate \
	data/calibration/pilot \
	--judge-model anthropic/claude-opus-5-6 \
	--judge-model openai/gpt-6.3-astra \
	--repeats 3 \
	--out tmp/calibration
```

- Repeat `--judge-model` to evaluate multiple judges on identical answers and
  compare them side by side.
- Pass `--repeats N` to run N independent gradings per answer and measure
  verdict stability. This differs from `--judge-votes K`, which runs a majority
  vote within one grading (pass the same `--judge-votes` value used in
  benchmark runs to calibrate that configuration).
- Pass `--split dev` or `--split holdout` to evaluate one split.
- Pass `--judge fake` to test a calibration set with fixed verdicts and no API
  calls.

`tdb calibrate` exits 0 when every criterion is judged and 3 when any judge
call fails. Failed calls record `error` verdicts and appear in the report with
their error messages.

## Report

| File | Contents |
| --- | --- |
| `calibration.json` | Full `CalibrationReport`: set digest and size, repeat count, and for each judge the model, prompt hash, SDK version, vote count, metrics, and every judgment with both judge and reviewer rationales |
| `calibration.md` | Tabular summary listing all disagreements and failed judge calls |
| `judge/<n>-<judge>/<repeat>/<question>/<answer>.json` | Raw judge requests and responses |

Each verdict corresponds to one repeat of one labeled criterion. The report
shows every metric with its denominator overall, by `Add` and `Deduct` kind,
and by split:

| Metric | Meaning |
| --- | --- |
| Agreement | Verdicts matching the expected verdict out of all verdicts (`unclear` and `error` never count as agreement) |
| False acceptance | Verdicts of `pass` where reviewers expect `fail`, out of all expected `fail` verdicts (for `Deduct`, an error the judge missed) |
| False rejection | Verdicts of `fail` where reviewers expect `pass`, out of all expected `pass` verdicts (for `Deduct`, an unwarranted penalty) |
| Unclear, Errors | Counts of `unclear` verdicts and verdicts lost to failed judge calls |
| Unstable | Labeled criteria whose verdict varied across repeats, out of all labeled criteria |

Because false acceptance inflates scores and false rejection deflates them, the
report tracks them separately. Inspect the disagreement list before interpreting
aggregate rates: in small sets a single case shifts a percentage by several
points, and a disagreement can also point to an ambiguous label or criterion.

To support comparisons between runs, the report records the calibration set
digest, scoring version, and each judge's model, prompt SHA-256 hash, SDK
version, and vote count.
