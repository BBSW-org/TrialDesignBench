"""Versioned data models shared across all TrialDesignBench stages.

All models are frozen and reject unknown fields so serialized artifacts either
validate cleanly or fail with an explicit error. Each model includes a
`schema_version` field.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "2"

TaskType = Literal["reproduction"]
"""Benchmark task type."""

QuestionType = Literal["extraction_only", "derivation_required"]
Importance = Literal["High", "Medium", "Low"]
ScoringKind = Literal["Add", "Deduct"]
"""Scoring kind for a criterion. `Add` is a requirement whose weight is earned
on `pass`. `Deduct` is a specific error whose weight is subtracted on `fail`."""
Verdict = Literal["pass", "fail", "unclear", "error"]
"""Verdict for one criterion from the answer's perspective: `pass` is a
satisfied requirement or an absent penalty error; `fail` is an unsatisfied
requirement or a committed penalty error. `unclear` leaves scores unchanged,
and `error` indicates a failed judge call."""
CheckStatus = Literal["pass", "fail", "error"]
QuestionStatus = Literal["scored", "unscorable", "error"]
GradeStatus = Literal["ok", "zeroed", "error"]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ---------------------------------------------------------------------------
# Dataset records
# ---------------------------------------------------------------------------


class SubmissionSource(_Model):
    """Which curated intake submission a task was imported from."""

    schema_version: str = SCHEMA_VERSION
    submission_id: str
    username: str
    submitted_at: str
    version: str | None = None
    intake_file: str
    intake_sha256: str
    selection: Literal["latest", "username"]
    candidates: int = Field(
        description="Number of intake submissions available for this trial."
    )


class DocumentRef(_Model):
    """Reference to the source document (protocol or SAP) visible to agents."""

    schema_version: str = SCHEMA_VERSION
    path: str = "document.md"
    sha256: str
    source: str | None = Field(
        default=None, description="Provenance note for the source document."
    )


class Question(_Model):
    """One evaluation question; agents receive only `skeleton()`."""

    schema_version: str = SCHEMA_VERSION
    id: str
    design_element: str
    design_element_other: str = ""
    question: str
    question_type: QuestionType

    def skeleton(self) -> dict[str, Any]:
        """Returns the prompt entry visible to agents with all answer fields
        set to `None`."""
        output: dict[str, Any]
        if self.question_type == "derivation_required":
            output = {
                "dimensions": {
                    "inputs_used": None,
                    "method": None,
                    "calculated_value": None,
                }
            }
        else:
            output = {"extracted_value": None}
        return {
            "id": self.id,
            "design_element": self.design_element,
            "question": self.question,
            "question_type": self.question_type,
            "output": output,
        }

    @property
    def design_element_label(self) -> str:
        if self.design_element_other:
            return f"{self.design_element} ({self.design_element_other})"
        return self.design_element


class TaskRecord(_Model):
    """Task definition visible to agents (`<task_id>/task.json`)."""

    schema_version: str = SCHEMA_VERSION
    id: str
    trial_id: str
    task_type: TaskType = "reproduction"
    source: SubmissionSource
    document: DocumentRef | None
    publicly_indexed: bool | None = Field(
        default=None,
        description=(
            "Whether the source document is publicly indexed (journal "
            "supplement or registry). None means unknown. Used to split "
            "results by training data exposure."
        ),
    )
    questions: tuple[Question, ...]

    def skeleton(self) -> dict[str, Any]:
        return {"prompt": [q.skeleton() for q in self.questions]}

    @property
    def design_elements(self) -> list[str]:
        return sorted({q.design_element for q in self.questions})


class Criterion(_Model):
    schema_version: str = SCHEMA_VERSION
    criterion_id: str
    criterion: str
    importance: Importance
    scoring: ScoringKind


class Rubric(_Model):
    schema_version: str = SCHEMA_VERSION
    artifact: str
    dimension: str = Field(
        description="Empty for extraction questions; `Inputs used`, `Method`, "
        "or `Calculated value` for derivation questions."
    )
    criteria: tuple[Criterion, ...]


class QuestionRubrics(_Model):
    schema_version: str = SCHEMA_VERSION
    question: Question
    rubrics: tuple[Rubric, ...]

    def criteria(self) -> list[tuple[Rubric, Criterion]]:
        return [(r, c) for r in self.rubrics for c in r.criteria]


class RubricSet(_Model):
    """Hidden grading specification (`rubrics.json`) omitted from agent containers."""

    schema_version: str = SCHEMA_VERSION
    task_id: str
    trial_id: str
    questions: tuple[QuestionRubrics, ...]


class DatasetTaskEntry(_Model):
    schema_version: str = SCHEMA_VERSION
    task_id: str
    trial_id: str
    digest: str
    has_document: bool


class DatasetManifest(_Model):
    """Canonical dataset index (`dataset.json`)."""

    schema_version: str = SCHEMA_VERSION
    dataset_version: str
    package_version: str
    created_at: datetime
    digest: str = Field(description="SHA-256 digest over the sorted task digests.")
    tasks: tuple[DatasetTaskEntry, ...]


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------


class Submission(_Model):
    """Artifacts discovered in a submission directory."""

    schema_version: str = SCHEMA_VERSION
    directory: str
    output_json_sha256: str | None
    output_r_sha256: str | None
    trajectory_path: str | None
    trajectory_sha256: str | None


class CheckResult(_Model):
    """Result of one deterministic check (`error` means the check could not run)."""

    schema_version: str = SCHEMA_VERSION
    name: str
    status: CheckStatus
    message: str
    blocking: bool = Field(
        description="Whether a status other than pass sets the task reward to 0."
    )
    details: dict[str, Any] = Field(default_factory=dict)


class NetworkViolation(_Model):
    schema_version: str = SCHEMA_VERSION
    subagent: str | None = Field(
        default=None,
        description="Subagent trajectory containing the step, formatted as "
        "embedded trajectory IDs joined with `/`, or None for the main "
        "agent trajectory.",
    )
    step_index: int
    step_id: int | str | None = None
    tool_name: str
    reason: str
    excerpt: str


class CriterionResult(_Model):
    schema_version: str = SCHEMA_VERSION
    criterion_id: str
    question_id: str
    dimension: str
    importance: Importance
    scoring: ScoringKind
    verdict: Verdict
    rationale: str
    evidence: str = ""
    votes: tuple[Verdict, ...] = ()
    raw_response_ref: str | None = None


class QuestionGrade(_Model):
    schema_version: str = SCHEMA_VERSION
    question_id: str
    question_type: QuestionType
    design_element: str
    status: QuestionStatus
    score: float | None = Field(
        description="`earned_weight` minus `penalty_weight`, not below 0, over "
        "`possible_weight`. None when the question has no `Add` criteria."
    )
    earned_weight: float = Field(description="Weight of the `Add` criteria passed.")
    penalty_weight: float = Field(
        description="Weight of the `Deduct` criteria failed: errors the answer commits."
    )
    possible_weight: float = Field(description="Weight of all `Add` criteria.")
    counts: dict[str, int] = Field(
        description="Verdicts over every criterion of the question, both kinds."
    )
    criteria: tuple[CriterionResult, ...]
    warnings: tuple[str, ...] = ()


class JudgeInfo(_Model):
    schema_version: str = SCHEMA_VERSION
    name: str
    model: str | None
    prompt_sha256: str
    sdk_version: str | None
    votes: int
    temperature: float | None


class TaskGrade(_Model):
    """Full grading result (`grade.json`)."""

    schema_version: str = SCHEMA_VERSION
    scoring_version: str
    package_version: str
    task_id: str
    trial_id: str
    status: GradeStatus
    score: float = Field(description="Reward score written to reward.json.")
    rubric_score: float | None = Field(
        description="Mean question score regardless of gating failures."
    )
    rubric_penalty: float | None = Field(
        description="Mean question score lost to `Deduct` criteria: "
        "`rubric_score` would be this much higher without penalties."
    )
    deterministic_pass_fraction: float
    zero_reasons: tuple[str, ...]
    checks: tuple[CheckResult, ...]
    network_violations: tuple[NetworkViolation, ...]
    questions: tuple[QuestionGrade, ...]
    by_dimension: dict[str, float]
    by_design_element: dict[str, float]
    by_question_type: dict[str, float]
    warnings: tuple[str, ...]
    judge: JudgeInfo
    submission: Submission
    rubrics_sha256: str
    graded_at: datetime


# ---------------------------------------------------------------------------
# Judge calibration
# ---------------------------------------------------------------------------

ExpectedVerdict = Literal["pass", "fail"]
"""Reviewer-assigned verdict for a calibration criterion."""
CalibrationSplit = Literal["dev", "holdout"]
"""Calibration split: tune prompt edits on `dev` and validate once on `holdout`."""


class CalibrationQuestion(QuestionRubrics):
    """Question and rubrics in a calibration set (`question.json`)."""

    source: str = Field(
        description="Document passage or derivation supporting the rubric criteria."
    )


class CalibrationLabel(_Model):
    schema_version: str = SCHEMA_VERSION
    expected: ExpectedVerdict
    rationale: str = Field(description="Reviewer rationale for the expected verdict.")


class CalibrationLabels(_Model):
    """Reviewer labels for one calibration answer (`labels.json`), hidden from
    the judge."""

    schema_version: str = SCHEMA_VERSION
    description: str = Field(description="Summary of what distinguishes this answer.")
    split: CalibrationSplit = "dev"
    reviewers: tuple[str, ...] = Field(
        default=(),
        description="Reviewers who labeled the answer independently and "
        "resolved disagreements.",
    )
    labels: dict[str, CalibrationLabel] = Field(
        description="Mapping from criterion ID to expected label."
    )


class CalibrationSetInfo(_Model):
    schema_version: str = SCHEMA_VERSION
    name: str
    digest: str = Field(description="Content digest of the calibration set directory.")
    questions: int
    answers: int
    labels: int
    reviewed_answers: int = Field(
        description="Answers labeled by at least the required number of reviewers."
    )


class CalibrationJudgment(_Model):
    """One labeled criterion of one answer evaluated by one judge across repeats."""

    schema_version: str = SCHEMA_VERSION
    answer_id: str
    criterion_id: str
    criterion: str
    scoring: ScoringKind
    split: CalibrationSplit
    expected: ExpectedVerdict
    expected_rationale: str = Field(description="Reviewer rationale.")
    verdicts: tuple[Verdict, ...] = Field(description="Judge verdict per repeat.")
    rationales: tuple[str, ...] = Field(description="Judge rationale per repeat.")


class CalibrationMetrics(_Model):
    """Aggregate counts and rates over a group of calibration judgments.

    Each rate keeps its numerator and denominator and is None when the
    denominator is 0.
    """

    schema_version: str = SCHEMA_VERSION
    labels: int
    verdicts: int = Field(description="`labels` multiplied by repeat count.")
    agree: int = Field(description="Verdicts matching `expected`.")
    agreement: float | None
    expected_fail: int = Field(description="Verdicts where `expected` is fail.")
    false_accept: int = Field(description="Expected fail verdicts judged pass.")
    false_acceptance: float | None
    expected_pass: int = Field(description="Verdicts where `expected` is pass.")
    false_reject: int = Field(description="Expected pass verdicts judged fail.")
    false_rejection: float | None
    unclear: int
    error: int
    unstable: int = Field(description="Labels whose verdict differed across repeats.")


class JudgeCalibration(_Model):
    schema_version: str = SCHEMA_VERSION
    judge: JudgeInfo
    overall: CalibrationMetrics
    by_scoring: dict[str, CalibrationMetrics]
    by_split: dict[str, CalibrationMetrics]
    judgments: tuple[CalibrationJudgment, ...]


class CalibrationReport(_Model):
    """Calibration report comparing judge verdicts against reviewer labels
    (`calibration.json`)."""

    schema_version: str = SCHEMA_VERSION
    package_version: str
    scoring_version: str
    calibration_set: CalibrationSetInfo
    split: CalibrationSplit | None = Field(
        description="Split filter applied to this run, or None for all answers."
    )
    repeats: int
    judges: tuple[JudgeCalibration, ...]
    generated_at: datetime


# ---------------------------------------------------------------------------
# Runs and reports
# ---------------------------------------------------------------------------


class AgentSpec(_Model):
    schema_version: str = SCHEMA_VERSION
    agent: str
    model: str
    agent_version: str | None
    effort: str | None = Field(
        default=None,
        description="Reasoning effort requested with `--effort` (also in "
        "`kwargs`), or None when using the unrecorded harness default.",
    )
    kwargs: dict[str, Any] = Field(default_factory=dict)
    env_keys: tuple[str, ...] = Field(
        default=(), description="Names (without values) of set agent env vars."
    )
    allowed_hosts: tuple[str, ...] = Field(
        description="Model API hosts allowed during `agent.run()`."
    )
    setup_hosts: tuple[str, ...] = Field(
        default=(),
        description="Extra hosts allowed during agent setup (empty when the "
        "CLI is preinstalled).",
    )
    import_path: str | None = Field(
        default=None,
        description="Harbor `import_path` of the plugin class in "
        "`trialdesignbench.harbor_agents`, or None if omitted.",
    )


class HarborPlugin(_Model):
    """Copy of `trialdesignbench.harbor_agents` imported by Harbor through
    `agents[].import_path` in `job.yaml`."""

    schema_version: str = SCHEMA_VERSION
    module: str
    path: str
    sha256: str


class NetworkPolicy(_Model):
    schema_version: str = SCHEMA_VERSION
    host_table_version: str
    agent_network_mode: str
    agent_allowed_hosts: tuple[str, ...] = Field(
        description="Task `[agent]` allowlist applied during `agent.run()`."
    )
    environment_network_mode: str = "allowlist"
    environment_allowed_hosts: tuple[str, ...] = Field(
        default=(),
        description="Task `[environment]` baseline allowlist applied during "
        "agent setup (agent hosts plus setup hosts).",
    )
    verifier_network_mode: str
    verifier_allowed_hosts: tuple[str, ...]
    disabled_tools: dict[str, tuple[str, ...]]
    mcp_servers: tuple[str, ...] = ()
    canary: bool


class RunManifest(_Model):
    """Provenance record for one `tdb run` invocation (`tdb-run.json`)."""

    schema_version: str = SCHEMA_VERSION
    package_version: str
    harbor_version: str | None
    job_name: str
    job_dir: str
    dataset_digest: str | None
    tasks_digest: str
    image_ref: str | None
    image_digest: str | None
    agents: tuple[AgentSpec, ...]
    auth_mode: Literal["api", "subscription"]
    skills: tuple[str, ...]
    judge_model: str | None
    n_attempts: int
    n_concurrent: int
    network_policy: NetworkPolicy
    repo_git_sha: str | None
    command: tuple[str, ...]
    harbor_plugin: HarborPlugin | None = Field(
        default=None,
        description="Plugin module placed on PYTHONPATH for `command`, or None "
        "if omitted.",
    )
    started_at: datetime
    finished_at: datetime | None = None
    exit_code: int | None = None


class TrialSummary(_Model):
    schema_version: str = SCHEMA_VERSION
    trial_name: str
    task_id: str
    agent: str
    model: str
    effort: str | None = Field(
        default=None,
        description="Reasoning effort level set for the trial; None for the "
        "harness default.",
    )
    status: Literal["graded", "zeroed", "error", "missing"]
    score: float
    rubric_score: float | None
    network_violations: int
    zero_reasons: tuple[str, ...]
    error: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None


class TaskAggregate(_Model):
    schema_version: str = SCHEMA_VERSION
    task_id: str
    n_attempts: int
    mean: float
    min: float
    max: float
    all_attempts_pass: bool


class AgentAggregate(_Model):
    schema_version: str = SCHEMA_VERSION
    agent: str
    model: str
    effort: str | None = None
    mean_score: float
    pass_rate: float
    n_tasks_total: int
    n_tasks_attempted: int
    missing_tasks: tuple[str, ...]
    errored_trials: tuple[str, ...]
    tasks: tuple[TaskAggregate, ...]
    by_question_type: dict[str, float]
    by_design_element: dict[str, float]
    by_dimension: dict[str, float]
    rubric_penalty: float | None = Field(
        description="Mean over graded trials of the rubric score lost to "
        "`Deduct` criteria. None without a graded trial."
    )
    input_tokens: int
    output_tokens: int
    cost_usd: float | None


class ReportSummary(_Model):
    """Aggregated benchmark results (`report.json`)."""

    schema_version: str = SCHEMA_VERSION
    package_version: str
    scoring_version: str
    threshold: float
    sources: tuple[str, ...]
    task_ids: tuple[str, ...]
    agents: tuple[AgentAggregate, ...]
    trials: tuple[TrialSummary, ...]
    canary_failures: tuple[str, ...] = ()
    generated_at: datetime
