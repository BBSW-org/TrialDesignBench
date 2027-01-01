"""Rubric judges that evaluate agent answers against hidden criteria.

Each judge maps `(question, criteria, artifacts)` to one verdict per criterion
without accessing other questions' rubrics. API judges subclass `ApiJudge` to
share the prompt, structured response schema, majority voting, retry backoff,
and logging, differing only in the provider API call. `FakeJudge` returns
deterministic verdicts for tests and dry runs.

## Naming convention

Every judge is named after its model provider in
`trialdesignbench.providers.PROVIDERS` (the `<provider>/` prefix used by
`tdb run --model`). For a provider `p`:

- Judge model: `p/<model>`, such as `anthropic/claude-opus-5-6`
  (`tdb build --judge-model`, `TDB_JUDGE_MODEL`, `tdb grade --judge-model`).
- Backend name: `p` (`tdb grade --judge`, `JudgeInfo.name`).
- Class name: `judge_class_name(p)` capitalizes each segment separated by
  hyphens and appends `Judge` (`AnthropicJudge`, `OpenaiJudge`, `XaiJudge`,
  `OpencodeGoJudge`).
- SDK extra: `judge-p` (`trialdesignbench[judge-anthropic]`); `judge` installs
  all SDK extras.
- Credentials and network host: inherited from `PROVIDERS[p]`.

`judge_backend()` maps a judge model string to its backend so `tdb build`
writes the matching API key variable and egress host into each task. Tests
enforce this convention for every class in `API_JUDGES`.

Provider SDKs are imported lazily so core and dataset commands do not require
them. `OpencodeGoJudge` uses only the Python standard library.
"""

from __future__ import annotations

import json
import os
import random
import time
import urllib.error
import urllib.request
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from typing import Any, ClassVar, Literal, NoReturn, Protocol

from trialdesignbench.provenance import package_version, sha256_text
from trialdesignbench.providers import PROVIDERS, Provider, split_model
from trialdesignbench.schema import (
    Criterion,
    CriterionResult,
    JudgeInfo,
    Question,
    Rubric,
    Verdict,
)
from trialdesignbench.scoring import CREDIT, PENALTY, majority_verdict

DEFAULT_JUDGE_MODEL = "anthropic/claude-opus-5-6"
JUDGE_MODEL_ENV = "TDB_JUDGE_MODEL"


def judge_class_name(provider: str) -> str:
    """Returns the expected judge class name for `provider`.

    Capitalizes each segment separated by hyphens and appends `Judge`
    (for example, `opencode-go` maps to `OpencodeGoJudge`).
    """
    return "".join(part.capitalize() for part in provider.split("-")) + "Judge"


@dataclass(frozen=True)
class JudgeBackend:
    """Provider configuration and default model for one rubric judge.

    `tdb build` writes `key_env` as `"${key_env}"` into `[verifier.env]` and
    `api_host` into the verifier allowlist; `tdb run` checks that `key_env` is
    set in the host environment.
    """

    provider: Provider
    """Model provider supplying the judge name, API key variable, and host."""
    default_model: str
    """Default `<provider>/<model>` used when `--judge-model` and
    `TDB_JUDGE_MODEL` are unset."""
    sdk: str | None = None
    """Official SDK distribution name installed by `judge-<provider>`, or None
    when using the standard library."""

    def __post_init__(self) -> None:
        if split_model(self.default_model)[0] != self.name:
            raise ValueError(
                f"default model {self.default_model!r} is not a {self.name}/ model"
            )

    @property
    def name(self) -> str:
        """Backend name (`JudgeInfo.name` and `--judge` option value)."""
        return self.provider.name

    @property
    def key_env(self) -> str:
        """Host environment variable containing the API key."""
        return self.provider.key_env

    @property
    def api_host(self) -> str:
        """Exact API hostname allowed in the verifier egress policy."""
        return self.provider.host

    @property
    def extra(self) -> str | None:
        """Optional dependency extra installing the SDK, or None if not needed."""
        return None if self.sdk is None else f"judge-{self.name}"

    def model_id(self, model: str) -> str:
        """Strips the `<provider>/` prefix from `model` for API requests."""
        return model.removeprefix(f"{self.name}/")


def judge_backend(model: str) -> JudgeBackend:
    """Returns the `JudgeBackend` selected by `<provider>/<model>`.

    Raises `ValueError` if `model` lacks a provider prefix or names a provider
    without a registered judge.
    """
    judges = ", ".join(JUDGE_BACKENDS)
    try:
        provider, _ = split_model(model)
    except ValueError as exc:
        raise ValueError(
            f"judge model {model!r} must be <provider>/<model> with provider "
            f"one of {judges}"
        ) from exc
    backend = JUDGE_BACKENDS.get(provider)
    if backend is None:
        raise ValueError(
            f"judge model {model!r} has no judge for provider {provider!r}; "
            f"judges: {judges}"
        )
    return backend


# Omit sampling parameters for these model families for forward compatibility,
# including older versions that still accept them.
_NO_SAMPLING_PREFIXES = (
    "claude-fable",
    "claude-mythos",
    "claude-opus",
    "claude-sonnet",
    "claude-haiku",
)

JUDGE_SYSTEM_PROMPT = """\
You are an expert clinical trial statistician grading one answer written by an \
AI agent. The agent was given the protocol or statistical analysis plan (SAP) \
of a Phase 3 trial and asked to reproduce its statistical design. It answered \
under a closed-book rule: only the provided document may be used.

You receive the question, the agent's answer for that question (a JSON entry \
from its output.json), for derivation questions the agent's full output.R, and \
a list of grading criteria written by a reviewer who knows the correct answer. \
Each criterion has a kind, "requirement" or "penalty".

A requirement criterion states something a correct answer contains. Judge \
each one independently:
- "pass": the answer clearly and correctly satisfies the criterion. Numeric \
values match the criterion within reasonable rounding unless the criterion \
demands more precision.
- "fail": the answer does not satisfy the criterion, contradicts it, omits the \
required content, or states the value is not derivable when the criterion \
expects a value.
- "unclear": the answer is ambiguous and a careful expert could not decide.

A penalty criterion describes a specific error, such as a false claim or a \
wrong method. It is not something the answer should contain. Judge whether \
the answer commits the error:
- "fail": the answer clearly commits the error the criterion describes. Quote \
the statement or code that commits it as evidence.
- "pass": the answer does not commit the error. An answer that leaves the \
topic out, or that is wrong in some other way, passes.
- "unclear": the answer is ambiguous and a careful expert could not decide \
whether it commits the error.
The requirement criteria tell you what the reviewer found in the document. \
Use them as the reference when a penalty criterion speaks of something that \
is not in the document. Judge a penalty criterion on its own terms: an answer \
can satisfy every requirement and still commit the error, and failing a \
requirement is not by itself the error.

Closed-book rule: every value should be traceable to the provided document \
(a section or page reference, or a calculation from traceable inputs). An \
answer that is correct but cites nothing is judged on the criterion alone. An \
answer that relies on or cites a source outside the document (a publication, \
press release, registry entry, amendment, or prior knowledge of the trial) \
fails every requirement criterion it supports with that source.

For criteria about the method, judge the explanation in the answer together \
with the R code. For criteria about calculated values, judge the reported \
value in the answer; use the R code only to understand how it was obtained.

For each criterion give a one or two sentence rationale and quote the exact \
excerpt of the answer or R code that supports your verdict as evidence (empty \
string if nothing relevant exists). Return exactly one result per criterion \
id, in the order given."""

_RESULT_SCHEMA_VERSION = "1"

CRITERION_KINDS: Mapping[str, str] = {CREDIT: "requirement", PENALTY: "penalty"}
"""What the judge prompt calls each scoring kind."""


def _result_schema(criterion_ids: Sequence[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "criterion_id": {"type": "string", "enum": list(criterion_ids)},
                        "verdict": {
                            "type": "string",
                            "enum": ["pass", "fail", "unclear"],
                        },
                        "rationale": {"type": "string"},
                        "evidence": {"type": "string"},
                    },
                    "required": ["criterion_id", "verdict", "rationale", "evidence"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["results"],
        "additionalProperties": False,
    }


def judge_prompt_sha256() -> str:
    """Hash identifying the judge prompt and response contract."""
    return sha256_text(
        JUDGE_SYSTEM_PROMPT
        + "\n--schema--\n"
        + json.dumps(_result_schema(["<id>"]), sort_keys=True)
        + f"\n--v{_RESULT_SCHEMA_VERSION}"
    )


@dataclass(frozen=True)
class JudgeArtifacts:
    """What the judge may see for one question."""

    output_entry: Mapping[str, Any] | None
    output_r: str | None


@dataclass
class JudgeOutput:
    results: list[CriterionResult]
    exchanges: list[dict[str, Any]] = field(default_factory=list)


class Judge(Protocol):
    def info(self) -> JudgeInfo: ...

    def judge(
        self,
        question: Question,
        criteria: Sequence[tuple[Rubric, Criterion]],
        artifacts: JudgeArtifacts,
    ) -> JudgeOutput: ...


def build_user_message(
    question: Question,
    criteria: Sequence[tuple[Rubric, Criterion]],
    artifacts: JudgeArtifacts,
) -> str:
    """Judge input for one question. Never includes other questions."""
    parts = [
        "## Question",
        json.dumps(
            {
                "id": question.id,
                "question_type": question.question_type,
                "design_element": question.design_element_label,
                "question": question.question,
            },
            indent=2,
            ensure_ascii=False,
        ),
        "## Agent answer (output.json entry)",
        json.dumps(artifacts.output_entry, indent=2, ensure_ascii=False),
    ]
    if question.question_type == "derivation_required":
        parts += [
            "## Agent output.R (full file)",
            "```r\n" + (artifacts.output_r or "# (output.R missing)") + "\n```",
        ]
    parts += [
        "## Criteria",
        json.dumps(
            [
                {
                    "criterion_id": c.criterion_id,
                    "kind": CRITERION_KINDS[c.scoring],
                    "dimension": r.dimension or "answer",
                    "importance": c.importance,
                    "criterion": c.criterion,
                }
                for r, c in criteria
            ],
            indent=2,
            ensure_ascii=False,
        ),
    ]
    return "\n\n".join(parts)


def _result(
    question: Question,
    rubric: Rubric,
    criterion: Criterion,
    verdict: Verdict,
    rationale: str,
    *,
    evidence: str = "",
    votes: Sequence[Verdict] = (),
    ref: str | None = None,
) -> CriterionResult:
    return CriterionResult(
        criterion_id=criterion.criterion_id,
        question_id=question.id,
        dimension=rubric.dimension,
        importance=criterion.importance,
        scoring=criterion.scoring,
        verdict=verdict,
        rationale=rationale,
        evidence=evidence,
        votes=tuple(votes),
        raw_response_ref=ref,
    )


def error_results(
    question: Question,
    criteria: Sequence[tuple[Rubric, Criterion]],
    message: str,
) -> list[CriterionResult]:
    """Marks every criterion of `question` as `error` with `message`."""
    return [_result(question, r, c, "error", message) for r, c in criteria]


class FakeJudge:
    """Deterministic judge for tests and dry runs.

    Looks up each criterion ID in `verdicts`, falls back to `rule(criterion,
    artifacts)` if provided, and otherwise returns `default`.
    """

    def __init__(
        self,
        verdicts: Mapping[str, Verdict] | None = None,
        *,
        rule: Callable[[Criterion, JudgeArtifacts], Verdict] | None = None,
        default: Verdict = "fail",
    ) -> None:
        self.verdicts = dict(verdicts or {})
        self.rule = rule
        self.default = default
        self.calls: list[str] = []

    def info(self) -> JudgeInfo:
        return JudgeInfo(
            name="fake",
            model=None,
            prompt_sha256=judge_prompt_sha256(),
            sdk_version=None,
            votes=1,
            temperature=None,
        )

    def judge(
        self,
        question: Question,
        criteria: Sequence[tuple[Rubric, Criterion]],
        artifacts: JudgeArtifacts,
    ) -> JudgeOutput:
        self.calls.append(question.id)
        results = []
        for rubric, criterion in criteria:
            if criterion.criterion_id in self.verdicts:
                verdict = self.verdicts[criterion.criterion_id]
            elif self.rule is not None:
                verdict = self.rule(criterion, artifacts)
            else:
                verdict = self.default
            results.append(
                _result(
                    question,
                    rubric,
                    criterion,
                    verdict,
                    "fake judge",
                    votes=(verdict,),
                )
            )
        exchange = {"judge": "fake", "question_id": question.id}
        return JudgeOutput(results=results, exchanges=[exchange])


class _Retryable(Exception):
    pass


def _parse_results(text: str, ids: Sequence[str]) -> dict[str, dict[str, str]]:
    """Validates a judge's JSON response against the expected criterion IDs.

    Raises `_Retryable` on any defect so malformed or incomplete structured
    outputs trigger a retry.
    """
    try:
        items = json.loads(text)["results"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise _Retryable(f"judge response is not valid JSON: {exc}") from exc
    if not isinstance(items, list):
        raise _Retryable("judge results are not a list")
    parsed: dict[str, dict[str, str]] = {}
    for item in items:
        if not isinstance(item, dict):
            raise _Retryable("judge result is not an object")
        cid = item.get("criterion_id")
        if not isinstance(cid, str):
            raise _Retryable(f"judge returned non-string criterion id {cid!r}")
        if cid in parsed:
            raise _Retryable(f"judge returned criterion {cid!r} twice")
        if item.get("verdict") not in ("pass", "fail", "unclear"):
            raise _Retryable(f"judge returned invalid verdict for {cid!r}")
        parsed[cid] = item
    if set(parsed) != set(ids):
        missing = sorted(set(ids) - set(parsed))
        extra = sorted(set(parsed) - set(ids))
        raise _Retryable(
            f"judge results do not match criteria (missing={missing}, extra={extra})"
        )
    return parsed


def supports_temperature(model: str) -> bool:
    """Checks whether `AnthropicJudge` sends an explicit temperature for `model`.

    Accepts the model ID with or without its `anthropic/` prefix.
    """
    return not model.rpartition("/")[2].startswith(_NO_SAMPLING_PREFIXES)


# Helpers for the two OpenAI wire protocols on plain dicts: OpenaiJudge dumps
# its SDK response objects, and OpencodeGoJudge parses HTTP JSON directly.


def _chat_completion_text(payload: Mapping[str, Any]) -> str:
    """Extracts message text from a Chat Completions payload."""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise _Retryable("judge response has no choices")
    choice = choices[0]
    message = choice.get("message") or {}
    if message.get("refusal"):
        raise RuntimeError("judge model refused the request")
    if choice.get("finish_reason") == "length":
        raise _Retryable("judge response truncated at max_tokens")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise _Retryable("judge response message is empty")
    return content


def _response_text(payload: Mapping[str, Any]) -> str:
    """Extracts message text from a Responses API payload."""
    status = payload.get("status")
    if status != "completed":
        detail = (payload.get("incomplete_details") or {}).get("reason") or (
            payload.get("error") or {}
        ).get("message")
        suffix = f": {detail}" if detail else ""
        raise _Retryable(f"judge response status {status!r}{suffix}")
    output = payload.get("output")
    if not isinstance(output, list):
        raise _Retryable("judge response has no output list")
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        parts = [p for p in item.get("content") or [] if isinstance(p, dict)]
        if any(p.get("type") == "refusal" for p in parts):
            raise RuntimeError("judge model refused the request")
        text = "".join(
            p.get("text", "") for p in parts if p.get("type") == "output_text"
        )
        if text.strip():
            return text
    raise _Retryable("judge response has no message text")


class ApiJudge(ABC):
    """Base class for judges backed by a model API.

    Evaluates all criteria for one question in a single API call. When
    `votes > 1`, repeats the call and combines verdicts by majority vote.
    Retries transient errors (`_Retryable`) with exponential backoff; if
    retries are exhausted or a nonretryable error occurs, marks all criteria
    for the question `error`. Records every attempt in the question's judge
    log.

    Subclasses set `backend`, implement `_request` to build the logged payload,
    and implement `_call_once` to execute one API call.
    """

    backend: ClassVar[JudgeBackend]

    def __init__(
        self,
        model: str | None = None,
        *,
        votes: int = 1,
        max_retries: int = 4,
        max_tokens: int = 16000,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if votes < 1:
            raise ValueError("votes must be >= 1")
        self.model = (
            model or os.environ.get(JUDGE_MODEL_ENV) or self.backend.default_model
        )
        if judge_backend(self.model) != self.backend:
            raise ValueError(
                f"{self.model!r} is not a model of the {self.backend.name} judge"
            )
        self.votes = votes
        self.max_retries = max_retries
        self.max_tokens = max_tokens
        self.temperature: float | None = None
        self._sleep = sleep

    @property
    def model_id(self) -> str:
        """The judge model without its provider prefix, as the API expects."""
        return self.backend.model_id(self.model)

    def info(self) -> JudgeInfo:
        return JudgeInfo(
            name=self.backend.name,
            model=self.model,
            prompt_sha256=judge_prompt_sha256(),
            sdk_version=self.sdk_version(),
            votes=self.votes,
            temperature=self.temperature,
        )

    def sdk_version(self) -> str | None:
        """Installed version of the backend's SDK, if the judge uses one."""
        if self.backend.sdk is None:
            return None
        try:
            return version(self.backend.sdk)
        except PackageNotFoundError:
            return None

    def _api_key(self) -> str:
        """The provider's API key from the environment, or a clear error."""
        key = os.environ.get(self.backend.key_env)
        if not key:
            raise RuntimeError(
                f"The {self.backend.provider.title} judge needs "
                f"{self.backend.key_env} in the environment."
            )
        return key

    @contextmanager
    def _importing_sdk(self) -> Iterator[None]:
        """Turn a missing SDK into an error naming the extra to install."""
        try:
            yield
        except ImportError as exc:
            raise RuntimeError(
                f"The {self.backend.provider.title} judge needs the "
                f"`{self.backend.sdk}` package: install "
                f"`trialdesignbench[{self.backend.extra}]`."
            ) from exc

    @abstractmethod
    def _request(
        self,
        question: Question,
        criteria: Sequence[tuple[Rubric, Criterion]],
        artifacts: JudgeArtifacts,
    ) -> dict[str, Any]:
        """The request for one question, recorded in the judge log."""

    @abstractmethod
    def _call_once(
        self, request: dict[str, Any], ids: Sequence[str]
    ) -> tuple[dict[str, dict[str, str]], dict[str, Any]]:
        """Make one call: (verdicts by criterion id, response record).

        Raise `_Retryable` for transient failures (see `_parse_results` for
        the reply) and anything else for failures a retry cannot fix, such
        as bad credentials or a refusal.
        """

    def judge(
        self,
        question: Question,
        criteria: Sequence[tuple[Rubric, Criterion]],
        artifacts: JudgeArtifacts,
    ) -> JudgeOutput:
        if not criteria:
            return JudgeOutput(results=[])
        ids = [c.criterion_id for _, c in criteria]
        request = self._request(question, criteria, artifacts)
        exchanges: list[dict[str, Any]] = []
        vote_results: list[dict[str, dict[str, str]]] = []
        for vote in range(self.votes):
            attempt = 0
            while True:
                record: dict[str, Any] = {"vote": vote, "attempt": attempt}
                try:
                    parsed, raw = self._call_once(request, ids)
                except _Retryable as exc:
                    record["error"] = str(exc)
                    exchanges.append(record)
                    if attempt >= self.max_retries:
                        return self._failed(question, criteria, request, exchanges)
                    self._sleep(min(60.0, 2.0**attempt + random.uniform(0, 1)))
                    attempt += 1
                    continue
                # Record all non-retryable failures, including auth and refusal.
                except Exception as exc:  # noqa: BLE001
                    record["error"] = f"{type(exc).__name__}: {exc}"
                    exchanges.append(record)
                    return self._failed(question, criteria, request, exchanges)
                record["response"] = raw
                exchanges.append(record)
                vote_results.append(parsed)
                break
        results = []
        for rubric, criterion in criteria:
            cid = criterion.criterion_id
            votes: list[Verdict] = [v[cid]["verdict"] for v in vote_results]  # type: ignore[misc]
            final = majority_verdict(votes)
            chosen = next(
                (v[cid] for v in vote_results if v[cid]["verdict"] == final),
                vote_results[0][cid],
            )
            results.append(
                _result(
                    question,
                    rubric,
                    criterion,
                    final,
                    chosen.get("rationale", ""),
                    evidence=chosen.get("evidence", ""),
                    votes=votes,
                    ref=f"judge/{question.id}.json",
                )
            )
        return JudgeOutput(
            results=results, exchanges=[{"request": request}, *exchanges]
        )

    def _failed(
        self,
        question: Question,
        criteria: Sequence[tuple[Rubric, Criterion]],
        request: dict[str, Any],
        exchanges: list[dict[str, Any]],
    ) -> JudgeOutput:
        last = exchanges[-1].get("error", "unknown error") if exchanges else ""
        results = [
            r.model_copy(update={"raw_response_ref": f"judge/{question.id}.json"})
            for r in error_results(question, criteria, f"judge failed: {last}")
        ]
        return JudgeOutput(
            results=results, exchanges=[{"request": request}, *exchanges]
        )


class AnthropicJudge(ApiJudge):
    """Judge backed by the Anthropic Messages API with structured JSON output.

    Needs the `anthropic` package (`trialdesignbench[judge-anthropic]`).
    Judge models are `anthropic/<id>`. Sends `temperature=0` except for model
    families using API sampling defaults (`supports_temperature`), including
    Haiku 5.5, which rejects `temperature=0`.
    """

    backend = JudgeBackend(PROVIDERS["anthropic"], DEFAULT_JUDGE_MODEL, sdk="anthropic")

    def __init__(
        self,
        model: str | None = None,
        *,
        votes: int = 1,
        max_retries: int = 4,
        max_tokens: int = 16000,
        client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(
            model,
            votes=votes,
            max_retries=max_retries,
            max_tokens=max_tokens,
            sleep=sleep,
        )
        self.temperature = 0.0 if supports_temperature(self.model_id) else None
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            with self._importing_sdk():
                import anthropic
            # Retries are handled here so each attempt is recorded.
            self._client = anthropic.Anthropic(api_key=self._api_key(), max_retries=0)
        return self._client

    def _request(
        self,
        question: Question,
        criteria: Sequence[tuple[Rubric, Criterion]],
        artifacts: JudgeArtifacts,
    ) -> dict[str, Any]:
        ids = [c.criterion_id for _, c in criteria]
        params: dict[str, Any] = {
            "model": self.model_id,
            "max_tokens": self.max_tokens,
            "system": JUDGE_SYSTEM_PROMPT,
            "messages": [
                {
                    "role": "user",
                    "content": build_user_message(question, criteria, artifacts),
                }
            ],
            "output_config": {
                "format": {"type": "json_schema", "schema": _result_schema(ids)}
            },
        }
        if self.temperature is not None:
            params["temperature"] = self.temperature
        return params

    def _call_once(
        self, request: dict[str, Any], ids: Sequence[str]
    ) -> tuple[dict[str, dict[str, str]], dict[str, Any]]:
        with self._importing_sdk():
            import anthropic

        try:
            response = self.client.messages.create(**request)
        except (
            anthropic.RateLimitError,
            anthropic.APIConnectionError,
            anthropic.InternalServerError,
        ) as exc:
            raise _Retryable(f"{type(exc).__name__}: {exc}") from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code >= 500 or exc.status_code in (408, 409, 429, 529):
                raise _Retryable(f"{type(exc).__name__}: {exc}") from exc
            raise
        raw = {
            "id": getattr(response, "id", None),
            "request_id": getattr(response, "_request_id", None),
            "model": getattr(response, "model", None),
            "stop_reason": response.stop_reason,
            "content": [
                block.to_dict() if hasattr(block, "to_dict") else str(block)
                for block in response.content
            ],
            "usage": response.usage.to_dict()
            if hasattr(response.usage, "to_dict")
            else None,
        }
        if response.stop_reason == "refusal":
            raise RuntimeError("judge model refused the request")
        if response.stop_reason == "max_tokens":
            raise _Retryable("judge response truncated at max_tokens")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise _Retryable("judge response has no text block")
        return _parse_results(text, ids), raw


class OpenaiJudge(ApiJudge):
    """Judge backed by the OpenAI Responses API with structured JSON output.

    Requires `openai` (`trialdesignbench[judge-openai]`) and `openai/<id>`
    models. Sets `store=false` so OpenAI does not retain requests, and omits
    sampling parameters because reasoning models reject them.
    `max_output_tokens` covers reasoning and answer tokens together.
    """

    backend = JudgeBackend(PROVIDERS["openai"], "openai/gpt-6.3-astra", sdk="openai")

    def __init__(
        self,
        model: str | None = None,
        *,
        votes: int = 1,
        max_retries: int = 4,
        max_tokens: int = 16000,
        timeout: float = 600.0,
        client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(
            model,
            votes=votes,
            max_retries=max_retries,
            max_tokens=max_tokens,
            sleep=sleep,
        )
        self.timeout = timeout
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            with self._importing_sdk():
                import openai
            # Retries are handled here so each attempt is recorded.
            self._client = openai.OpenAI(
                api_key=self._api_key(), max_retries=0, timeout=self.timeout
            )
        return self._client

    def _request(
        self,
        question: Question,
        criteria: Sequence[tuple[Rubric, Criterion]],
        artifacts: JudgeArtifacts,
    ) -> dict[str, Any]:
        ids = [c.criterion_id for _, c in criteria]
        return {
            "model": self.model_id,
            "instructions": JUDGE_SYSTEM_PROMPT,
            "input": build_user_message(question, criteria, artifacts),
            "max_output_tokens": self.max_tokens,
            "store": False,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "grade",
                    "strict": True,
                    "schema": _result_schema(ids),
                }
            },
        }

    def _call_once(
        self, request: dict[str, Any], ids: Sequence[str]
    ) -> tuple[dict[str, dict[str, str]], dict[str, Any]]:
        with self._importing_sdk():
            import openai

        try:
            response = self.client.responses.create(**request)
        except (
            openai.RateLimitError,
            openai.APIConnectionError,
            openai.InternalServerError,
        ) as exc:
            raise _Retryable(f"{type(exc).__name__}: {exc}") from exc
        except openai.APIStatusError as exc:
            if exc.status_code >= 500 or exc.status_code in (408, 409, 429):
                raise _Retryable(f"{type(exc).__name__}: {exc}") from exc
            raise
        payload = response.model_dump(mode="json")
        raw = {
            "id": payload.get("id"),
            "request_id": getattr(response, "_request_id", None),
            "model": payload.get("model"),
            "status": payload.get("status"),
            "usage": payload.get("usage"),
        }
        text = _response_text(payload)
        return _parse_results(text, ids), {**raw, "output_text": text}


# gRPC status codes a retry may fix (by name, so `grpc` stays a lazy import).
_GRPC_RETRYABLE = (
    "UNAVAILABLE",
    "RESOURCE_EXHAUSTED",
    "DEADLINE_EXCEEDED",
    "ABORTED",
    "INTERNAL",
    "UNKNOWN",
)


class XaiJudge(ApiJudge):
    """Judge backed by the xAI gRPC API through `xai-sdk`.

    Requires `xai-sdk` (`trialdesignbench[judge-xai]`) and `xai/<id>` models.
    Connects over gRPC to `api.x.ai:443` (matching the REST API hostname for
    the verifier allowlist), requests JSON schema output without sampling
    parameters, and disables SDK transport retries so every attempt appears in
    the judge log.
    """

    backend = JudgeBackend(PROVIDERS["xai"], "xai/grok-4.7", sdk="xai-sdk")

    def __init__(
        self,
        model: str | None = None,
        *,
        votes: int = 1,
        max_retries: int = 4,
        max_tokens: int = 16000,
        timeout: float = 600.0,
        client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(
            model,
            votes=votes,
            max_retries=max_retries,
            max_tokens=max_tokens,
            sleep=sleep,
        )
        self.timeout = timeout
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            with self._importing_sdk():
                import xai_sdk
            self._client = xai_sdk.Client(
                api_key=self._api_key(),
                timeout=self.timeout,
                channel_options=[("grpc.enable_retries", 0)],
            )
        return self._client

    def _request(
        self,
        question: Question,
        criteria: Sequence[tuple[Rubric, Criterion]],
        artifacts: JudgeArtifacts,
    ) -> dict[str, Any]:
        """Builds a plain dict request converted to protobuf in `_call_once`."""
        ids = [c.criterion_id for _, c in criteria]
        return {
            "model": self.model_id,
            "system": JUDGE_SYSTEM_PROMPT,
            "user": build_user_message(question, criteria, artifacts),
            "max_tokens": self.max_tokens,
            "schema": _result_schema(ids),
        }

    def _call_once(
        self, request: dict[str, Any], ids: Sequence[str]
    ) -> tuple[dict[str, dict[str, str]], dict[str, Any]]:
        with self._importing_sdk():
            import grpc
            from google.protobuf.json_format import MessageToDict
            from xai_sdk.chat import system, user
            from xai_sdk.proto import chat_pb2

        response_format = chat_pb2.ResponseFormat(
            format_type=chat_pb2.FORMAT_TYPE_JSON_SCHEMA,
            schema=json.dumps(request["schema"]),
        )
        try:
            chat = self.client.chat.create(
                model=request["model"],
                messages=[system(request["system"]), user(request["user"])],
                max_tokens=request["max_tokens"],
                response_format=response_format,
            )
            response = chat.sample()
        except grpc.RpcError as exc:
            code = exc.code()  # type: ignore[attr-defined]
            summary = f"{code.name}: {exc.details()}"  # type: ignore[attr-defined]
            if code.name in _GRPC_RETRYABLE:
                raise _Retryable(summary) from exc
            raise RuntimeError(summary) from exc
        raw = {
            "id": response.id,
            "model": request["model"],
            "finish_reason": response.finish_reason,
            "usage": MessageToDict(response.usage, preserving_proto_field_name=True),
        }
        if response.finish_reason in ("REASON_MAX_LEN", "REASON_MAX_CONTEXT"):
            raise _Retryable("judge response truncated at max_tokens")
        text = response.content
        if not isinstance(text, str) or not text.strip():
            raise _Retryable("judge response message is empty")
        return _parse_results(text, ids), {**raw, "output_text": text}


GoProtocol = Literal["chat", "responses"]
"""OpenAI protocols of the OpenCode Go gateway: Chat Completions or Responses."""


class OpencodeGoJudge(ApiJudge):
    """Judge backed by the OpenCode Go gateway (OpenAI compatible API).

    Uses only the Python standard library and accepts `opencode-go/<id>` models
    from the gateway catalog. Defaults to Chat Completions and switches once to
    Responses if the gateway returns `ModelProtocolUnsupported`. Sends a stable
    `x-opencode-session` header and a `trialdesignbench/<version>` user agent
    because the gateway blocks default HTTP library user agents.

    Some OpenCode Go models (such as `beam-contributor`) train on request data
    and fail with HTTP 400 unless workspace privacy settings permit training
    endpoints. Keep that setting disabled because the judge sends hidden
    rubrics, and use models served without it such as `opencode-go/grok-4.7`.
    """

    backend = JudgeBackend(PROVIDERS["opencode-go"], "opencode-go/grok-4.7")
    base_url = "https://opencode.ai/inference/go/openai/v1"
    """Base URL of the OpenCode Go OpenAI compatible endpoint."""

    def __init__(
        self,
        model: str | None = None,
        *,
        votes: int = 1,
        max_retries: int = 4,
        max_tokens: int = 16000,
        timeout: float = 120.0,
        session_id: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(
            model,
            votes=votes,
            max_retries=max_retries,
            max_tokens=max_tokens,
            sleep=sleep,
        )
        self.timeout = timeout
        self.session_id = session_id or uuid.uuid4().hex
        self.protocol: GoProtocol = "chat"
        self._switched = False

    def _request(
        self,
        question: Question,
        criteria: Sequence[tuple[Rubric, Criterion]],
        artifacts: JudgeArtifacts,
    ) -> dict[str, Any]:
        """Builds a shared request payload serialized by `_body`."""
        ids = [c.criterion_id for _, c in criteria]
        return {
            "model": self.model_id,
            "system": JUDGE_SYSTEM_PROMPT,
            "user": build_user_message(question, criteria, artifacts),
            "max_tokens": self.max_tokens,
            "schema": _result_schema(ids),
        }

    def _body(self, request: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Endpoint path and wire body of `request` in the current protocol."""
        schema = {"name": "grade", "schema": request["schema"], "strict": True}
        if self.protocol == "responses":
            return "/responses", {
                "model": request["model"],
                "instructions": request["system"],
                "input": request["user"],
                "max_output_tokens": request["max_tokens"],
                "text": {"format": {"type": "json_schema", **schema}},
            }
        return "/chat/completions", {
            "model": request["model"],
            "messages": [
                {"role": "system", "content": request["system"]},
                {"role": "user", "content": request["user"]},
            ],
            "max_tokens": request["max_tokens"],
            "response_format": {"type": "json_schema", "json_schema": schema},
        }

    def _call_once(
        self, request: dict[str, Any], ids: Sequence[str]
    ) -> tuple[dict[str, dict[str, str]], dict[str, Any]]:
        path, body = self._body(request)
        payload = self._post(path, body)
        raw = {
            "protocol": self.protocol,
            "id": payload.get("id"),
            "model": payload.get("model"),
            "usage": payload.get("usage"),
        }
        text = (
            _response_text(payload)
            if self.protocol == "responses"
            else _chat_completion_text(payload)
        )
        return _parse_results(text, ids), {**raw, "output_text": text}

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(body).encode(),
            method="POST",
            headers={
                "Authorization": f"Bearer {self._api_key()}",
                "Content-Type": "application/json",
                "User-Agent": f"trialdesignbench/{package_version()}",
                "x-opencode-session": self.session_id,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            self._raise_http_error(exc)
        except (urllib.error.URLError, TimeoutError) as exc:
            raise _Retryable(f"{type(exc).__name__}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise _Retryable(f"judge response is not JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise _Retryable("judge response is not a JSON object")
        return payload

    def _raise_http_error(self, exc: urllib.error.HTTPError) -> NoReturn:
        """Classify a gateway error: protocol switch, retry, or give up."""
        detail = exc.read().decode("utf-8", "replace").strip()
        error_type = None
        try:
            error = json.loads(detail).get("error")
            if isinstance(error, dict):
                error_type = error.get("type")
                detail = str(error.get("message") or detail)
        except (json.JSONDecodeError, AttributeError):
            pass
        summary = f"HTTP {exc.code}: {detail[:300] or exc.reason}"
        if error_type == "ModelProtocolUnsupported":
            if self._switched:
                raise RuntimeError(
                    f"{summary}; the model supports neither protocol"
                ) from exc
            self._switched = True
            self.protocol = "responses" if self.protocol == "chat" else "chat"
            raise _Retryable(f"{summary}; switching to {self.protocol}") from exc
        if exc.code >= 500 or exc.code in (408, 409, 429):
            raise _Retryable(summary) from exc
        raise RuntimeError(summary) from exc


API_JUDGES: tuple[type[ApiJudge], ...] = (
    AnthropicJudge,
    OpenaiJudge,
    XaiJudge,
    OpencodeGoJudge,
)
"""Judges that call a model API, in `PROVIDERS` order. A new backend is an
`ApiJudge` subclass named by the naming rule, with its own `JudgeBackend`,
added here."""

JUDGE_BACKENDS: Mapping[str, JudgeBackend] = {
    cls.backend.name: cls.backend for cls in API_JUDGES
}
"""Backends by name; `judge_backend` selects one from a judge model string."""


def make_judge(
    model: str | None = None, *, backend: str | None = None, votes: int = 1
) -> ApiJudge:
    """Instantiates the `ApiJudge` matching `model` or `backend`.

    Defaults `model` to `TDB_JUDGE_MODEL` and then the backend's default. If
    `backend` is provided, `model` must belong to that backend. Raises
    `ValueError` on unknown backends or mismatched providers.
    """
    model = model or os.environ.get(JUDGE_MODEL_ENV)
    if backend is None:
        backend = judge_backend(model or DEFAULT_JUDGE_MODEL).name
    for cls in API_JUDGES:
        if cls.backend.name == backend:
            return cls(model, votes=votes)
    raise ValueError(
        f"unknown judge backend {backend!r}; backends: {', '.join(JUDGE_BACKENDS)}"
    )
