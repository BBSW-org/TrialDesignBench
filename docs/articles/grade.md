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

The grader is a pure function of the submission artifacts, the rubrics, and
the judge configuration. Inside Harbor, `tests/test.sh` runs it as
`tdb grade /app --rubrics /tests/rubrics.json --out /logs/verifier
--trajectory /logs/agent/trajectory.json`. The same command grades any
directory with `output.json` and `output.R`, such as third-party submissions
or subscription-based manual runs.

## Fail loudly

A grading error never produces a passing or silently partial score. Every
problem is an explicit status in `grade.json`, and any gating failure sets the
reward score to 0 while the raw `rubric_score` is kept.

| `status` | Meaning |
| --- | --- |
| `ok` | all gates passed; `score = rubric_score` |
| `zeroed` | a gate failed (bad `output.json`, `output.R` failed, network violation); `score = 0` |
| `error` | something could not be checked (no R runtime, no trajectory, judge failure); `score = 0` |

`tdb grade` exits 0 after writing its outputs, or 3 when the status is
`error`.

## Deterministic checks

| Check | Blocking | Pass when |
| --- | --- | --- |
| `output_json` | yes | `output.json` parses; it has a single top-level `output` array; ids match the skeleton exactly (none missing, extra, or duplicated); no fields added, removed, or renamed; skeleton values unchanged; every previously null field is filled (a "not derivable" string counts, blank strings do not) |
| `output_r` | yes | `output.R` exists and `Rscript output.R` exits 0 within the timeout (default 600 s). It runs in a scratch copy of the submission. A missing R runtime is `error`, never `pass`. |
| `numeric_format` | no | every `calculated_value` has a number with at least 4 decimals and none with 1 to 3, or says the value is not derivable. Reported only. |
| `network` | yes | the ATIF trajectory has no web tool calls (`WebSearch`, `WebFetch`, `web_search`, `web_fetch`, `web_search_call`, `google_web_search`, matched case-insensitively), no `http(s)://` URL in any tool arguments, and no shell command using `curl`, `wget`, `download.file`, `httr`, `requests`, `urllib`, `pip install`, `install.packages`, or `git clone`. Subagent trajectories embedded in the trajectory (`subagent_trajectories`) are scanned the same way. Each hit is listed under `network_violations` with its step index and, for a subagent's step, the `subagent` it belongs to. A missing trajectory, or one with a part that cannot be read, is `error`. |

The trajectory is taken from `--trajectory`, else `<submission>/trajectory.json`,
else `/logs/agent/trajectory.json`. External submissions without a trajectory
cannot be verified as closed book and therefore score 0 (their
`rubric_score` is still reported).

The URL rule is deliberately strict: a URL written into a file through a tool
call (for example a comment in `output.R`) also counts. Review
`network_violations` in `grade.json` when a trial is zeroed.

The web tool names cover the supported agents. Before an agent is added, its
provider-side tool names must appear in this list and in a probe trajectory
(see [Closed book](closed-book.md#where-each-agents-web-tools-run)); a call
that Harbor does not record cannot be detected here.

## Rubric judging

Each question's criteria go to the judge in one call. The judge sees the
question, the agent's `output.json` entry for that question, and for
derivation questions the full `output.R`. It never sees other questions'
rubrics. Each criterion gets `pass`, `fail`, or `unclear` with a rationale and
a quoted evidence excerpt.

A criterion is one of two kinds, set by its `scoring` value, and the judge is
told which:

| `scoring` | Kind | The criterion describes | `pass` | `fail` |
| --- | --- | --- | --- | --- |
| `Add` | requirement | something a correct answer contains | the answer satisfies it | the answer does not satisfy it |
| `Deduct` | penalty | a specific error, such as a false claim or a wrong method | the answer does not commit it | the answer clearly commits it |

A verdict is read from the answer's side for both kinds: `pass` is good for
the answer and `fail` is bad. An answer that leaves a topic out, or is wrong
in another way, does not commit the error of a penalty criterion and passes
it. `unclear` means a careful expert could not decide.

A question the submission has no entry for is not sent to the judge: its
requirements fail and its penalties pass.

The judge model's provider selects the judge: `anthropic/claude-opus-5-5`
(the default, `AnthropicJudge`) unless `--judge-model` or `TDB_JUDGE_MODEL`
says otherwise, and `openai/`, `xai/`, and `opencode-go/` models select the
OpenAI, xAI, and OpenCode Go judges. All use structured JSON output with the
same prompt. Model choice, sampling settings, credentials, and network access
are covered in [Judge](judge.md). Transient errors (rate limits,
5xx, truncated or malformed responses) are retried with backoff. After the
retries, every criterion of that question is marked `error`. `--judge-votes K`
repeats the call K times and takes the majority; ties are `unclear` and any
error vote is `error`. A tie moves no score: a tied requirement earns nothing
and a tied penalty costs nothing.

The judge prompt enforces the closed-book rule: an answer that relies on a
source outside the provided document fails the requirements it supports.

`FakeJudge` gives deterministic verdicts from a mapping or a rule, for tests.
`--judge fake --fake-verdict pass` exposes it on the CLI for dry runs.

## Scoring (`scoring_version = "2"`)

- Criterion weight by importance: High 3, Medium 2, Low 1.
- For a question, `possible` is the weight of its requirements, `earned` the
  weight of the requirements that passed, and `penalty` the weight of the
  penalties that failed.
- Question score = max(0, `earned` - `penalty`) / `possible`.
- `unclear` earns no credit and costs no penalty. `error` does the same and
  also zeroes the reward (see [Fail loudly](#fail-loudly)).
- Task `rubric_score` = mean of question scores. A question without
  requirements has nothing to earn: it is unscorable, not judged, left out
  of the mean, and reported as a warning. `tdb dataset import` rejects such
  a question, so this happens only with rubrics written by hand.
- Task `rubric_penalty` = mean over questions of the score lost to penalties,
  `earned` / `possible` minus the question score. `rubric_score` +
  `rubric_penalty` is what the answers would score with no penalty applied.
- Breakdowns: per rubric dimension, per design element, and per question
  type. For a dimension, each question's criteria of that dimension are
  scored by the rule above, and the results are pooled over questions by
  weight (extraction questions under `extraction`). A penalty counts in the
  dimension of its rubric; where its question has no requirement in that
  dimension, it lowers the question score only.
- Reward `score` = `rubric_score` if every blocking check passed and no
  criterion errored, else 0.

For example, a question has requirements worth 17 and one High penalty. An
answer that meets every requirement and also commits the error scores
(17 - 3) / 17 = 0.82; the same answer without the error scores 1.

Three properties of the rule are deliberate:

- **A penalty can only lower a score.** Penalties are not in the denominator,
  so an answer earns nothing for an error it did not make and a rubric with
  many penalties is not easier than one with few.
- **A false claim is not free.** With requirements alone, an answer that adds
  an invented procedure to a correct one scores the same as the correct
  answer, and listing every plausible alternative is the best strategy.
- **A question score is never negative.** Errors in one question do not cancel
  credit earned in another, in the rubric score or in a dimension.

## Outputs

| File | Content |
| --- | --- |
| `grade.json` | full `TaskGrade`: checks, violations, per-criterion verdicts, breakdowns, judge model, prompt hash, SDK version, submission hashes |
| `reward.json` | `{"reward", "score", "rubric", "deterministic"}`; Harbor reads `reward` as the headline |
| `reward-details.json` | per-criterion tree rendered by `harbor view`; a penalty has a negative weight and the value 1 when the answer commits the error |
| `rscript-stdout.txt`, `rscript-stderr.txt` | captured `Rscript` output |
| `judge/<question_id>.json` | raw judge requests and responses |
