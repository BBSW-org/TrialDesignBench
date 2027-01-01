# Grade

```text
uv run tdb grade \
  <submission_dir> \
  --rubrics rubrics.json \
  --out <dir> \
  [--trajectory trajectory.json] \
  [--judge anthropic|openai|xai|opencode-go|fake] \
  [--judge-model <provider>/<model>] \
  [--judge-votes K]
```

`tdb grade` takes submission artifacts, hidden rubrics, and judge settings and
writes `grade.json`. Inside Harbor, `tests/test.sh` runs
`tdb grade /app --rubrics /tests/rubrics.json --out /logs/verifier
--trajectory /logs/agent/trajectory.json`. You can run the same command locally
on any directory containing `output.json` and `output.R`, such as external
submissions or manual subscription runs.

## Grading statuses

Every grading failure writes an explicit status in `grade.json` and sets the
reward score to 0 while keeping the raw `rubric_score`. A grading error never
produces a passing or partial reward score.

| `status` | Meaning |
| --- | --- |
| `ok` | All blocking checks passed; `score = rubric_score` |
| `zeroed` | A blocking check failed (invalid `output.json`, `output.R` error, or network violation); `score = 0` |
| `error` | A check could not run (missing R runtime, missing or unreadable trajectory, or failed judge call); `score = 0` |

`tdb grade` exits 0 after writing its output files, or 3 when `status` is
`error`.

## Deterministic checks

| Check | Blocking | Pass condition |
| --- | --- | --- |
| `output_json` | Yes | `output.json` parses as JSON with a single top level `output` array; question IDs match the skeleton with none missing, extra, or duplicated; no fields are added, removed, or renamed; skeleton values match; and every previously `null` field has a nonblank value (a "not derivable" string passes). |
| `output_r` | Yes | `output.R` exists and `Rscript output.R` exits 0 within the timeout (default: 600 s) in a scratch copy of the submission. A missing R runtime records `error`. |
| `numeric_format` | No | Every `calculated_value` contains a number with at least 4 decimal places and none with 1 to 3 decimal places, or states that the value is not derivable. Reported only. |
| `network` | Yes | The ATIF trajectory contains no web tool calls (`WebSearch`, `WebFetch`, `web_search`, `web_fetch`, `web_search_call`, or `google_web_search`, ignoring case), no `http(s)://` URL in tool arguments, and no shell command calling `curl`, `wget`, `download.file`, `httr`, `requests`, `urllib`, `pip install`, `install.packages`, or `git clone`. Embedded subagent trajectories (`subagent_trajectories`) are scanned recursively. Violations appear under `network_violations` with their step index and, for subagent steps, a `subagent` identifier. A missing or unreadable trajectory records `error`. |

`tdb grade` loads the trajectory from `--trajectory`, falling back to
`<submission>/trajectory.json` and then `/logs/agent/trajectory.json`. External
submissions without a trajectory cannot be verified as closed book, so their
reward score is 0 while their `rubric_score` stays in `grade.json`.

The URL check matches any `http(s)://` string in tool arguments, including a
URL written into a file such as a comment in `output.R`. Inspect
`network_violations` in `grade.json` whenever a trial is zeroed.

The list of web tool names covers all supported agents. Before supporting a new
agent, add its hosted web tool names to this list and confirm that a probe
trajectory records them (see
[Closed book](closed-book.md#where-each-agents-web-tools-run)). Calls omitted
from Harbor's trajectory cannot be detected here.

## Rubric judging

The grader sends all criteria for one question to the judge in a single API
call. The judge receives the question, the agent's `output.json` entry for that
question, and (for derivation questions) the full `output.R`. It does not
receive rubrics for other questions. For each criterion, the judge returns
`pass`, `fail`, or `unclear` along with a rationale and quoted evidence.

Each criterion has one of two kinds set by its `scoring` value, which the judge
prompt explains:

| `scoring` | Kind | Description | `pass` | `fail` |
| --- | --- | --- | --- | --- |
| `Add` | Requirement | Element that a correct answer contains | Answer satisfies it | Answer does not satisfy it |
| `Deduct` | Penalty | Specific error, such as a false claim or wrong method | Answer does not commit it | Answer clearly commits it |

Both kinds record verdicts from the answer's perspective: `pass` favors the
answer and `fail` counts against it. An answer that omits a topic or is wrong
in an unrelated way passes a penalty criterion. `unclear` means an expert could
not determine the verdict from the answer.

If a submission lacks an entry for a question, the grader skips the judge call,
marks all requirements `fail`, and marks all penalties `pass`.

The provider prefix of `--judge-model` (or `TDB_JUDGE_MODEL`) selects the judge
implementation: `anthropic/claude-opus-5-6` (`AnthropicJudge`) by default, or
the OpenAI, xAI, and OpenCode Go judges for `openai/`, `xai/`, and
`opencode-go/` models. All judges use structured JSON output and the same
prompt. For model choices, sampling parameters, credentials, and network
access, see [Judge](judge.md). Transient errors (rate limits, 5xx responses,
and truncated or malformed responses) retry with backoff; if all retries fail,
every criterion for that question becomes `error`. Pass `--judge-votes K` to
repeat each call K times and take the majority verdict. Ties resolve to
`unclear` (earning no credit and costing no penalty), and any `error` vote
makes the criterion `error`.

The judge prompt enforces closed book rules: any answer relying on sources
outside the provided document fails the requirements that depend on those
sources.

`FakeJudge` returns deterministic verdicts from a mapping or fixed rule for
tests. Pass `--judge fake --fake-verdict pass` on the CLI for dry runs.

## Scoring

Scoring uses `scoring_version = "2"`:

- Importance weights: High = 3, Medium = 2, Low = 1.
- For each question, `possible` is the total weight of its requirements,
  `earned` is the weight of passed requirements, and `penalty` is the weight of
  failed penalties.
- Question score = `max(0, earned - penalty) / possible`.
- `unclear` earns no credit and applies no penalty. `error` does the same and
  sets the task reward to 0 (see [Grading statuses](#grading-statuses)).
- Task `rubric_score` is the mean of question scores. Any question without
  requirements is unscorable, skipped during judging, excluded from the mean,
  and reported as a warning (`tdb dataset import` rejects such questions, so
  this occurs only with handwritten rubrics).
- Task `rubric_penalty` is the mean score lost to penalties across questions
  (`earned / possible` minus the question score). Adding `rubric_score` and
  `rubric_penalty` gives the score before penalties.
- Breakdowns are computed by rubric dimension, design element, and question
  type. Within a dimension, each question's criteria are scored using the rule
  above and pooled across questions by weight (extraction questions appear
  under `extraction`). A penalty applies to its rubric's dimension; if the
  question has no requirement in that dimension, the penalty lowers only the
  question score.
- Task reward `score` equals `rubric_score` when all blocking checks pass and
  no criterion errors; otherwise it is 0.

For example, suppose a question has requirements totaling weight 17 and one
High penalty (weight 3). An answer that meets all requirements and commits the
error scores (17 - 3) / 17 = 0.82; the same answer without the error scores 1.

This formula has three key properties:

- Penalties only reduce scores. Because penalties stay out of the denominator,
  an answer earns no extra credit for avoiding errors, and adding penalties
  does not inflate scores.
- False claims carry a cost. Under requirements alone, adding an invented
  procedure beside a correct one would score the same as the correct answer.
- Question scores stay nonnegative. Errors on one question cannot subtract
  credit earned on another question, either in the overall rubric score or in a
  dimension breakdown.

## Outputs

| File | Contents |
| --- | --- |
| `grade.json` | Full `TaskGrade`: checks, violations, criterion verdicts, breakdowns, judge model, prompt hash, SDK version, and submission hashes |
| `reward.json` | `{"reward", "score", "rubric", "deterministic"}`; Harbor reads `reward` as the primary metric |
| `reward-details.json` | Criterion tree rendered by `harbor view`; penalties carry a negative weight and value 1 when committed |
| `rscript-stdout.txt`, `rscript-stderr.txt` | Captured `Rscript` output |
| `judge/<question_id>.json` | Raw judge requests and responses |
