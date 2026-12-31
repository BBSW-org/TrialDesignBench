# Build

`tdb build` turns canonical dataset tasks into Harbor task directories.

```text
uv run tdb build \
  tmp/dataset \
  --out tmp/tasks \
  [--image REF] \
  [--task-ids ID ...] \
  [--allow-missing-figures]
```

## Task layout

```text
<tasks_dir>/
  tdb-build.json     Dataset digest, package version, template hash, image, time
  <task_id>/
    task.toml
    instruction.md
    environment/     Empty when a prebuilt image is used and the document has
                     no figures; otherwise a Dockerfile and images/
    tests/
      Dockerfile     FROM <image> + COPY test.sh rubrics.json
      test.sh        Runs `tdb grade`
      rubrics.json   Hidden rubrics
```

No `solution/` is generated yet. An oracle solution can be added later so
Harbor's `oracle` agent can sanity check each task.

## instruction.md

The instruction is, in order:

1. the prompt template (the packaged copy of the intake
   `template_system_prompt.txt`, or `--prompt-template FILE`),
2. a sandbox note: offline except the model API, R packages preinstalled,
   `install.packages()` and web access will fail,
3. the question block as JSON (`{"prompt": [...]}` with nulled outputs),
4. the required output paths `/app/output.json` and `/app/output.R`,
5. the source document.

First-party harnesses expose no system prompt slot, so the template is the
instruction preamble by design. The instruction never contains rubric text;
the test suite checks this.

The instruction has no size limit of its own: a full protocol of several
hundred kilobytes is expected. `tdb run` delivers it to the agent through an
uploaded file, because Harbor's own transport (one exec argument or
environment variable) fails above 128 KiB; see
[Run](run.md#how-the-instruction-reaches-the-agent). Model context windows
still apply.

## Figures

Protocols often state part of the design only in a figure, such as the alpha
passing rules in a multiplicity graph. When `document.md` links to figures
(see [Dataset](dataset.md#import)), `tdb build` copies them to
`environment/images/` and writes `environment/Dockerfile`:

```dockerfile
FROM <image>

COPY --chmod=755 images/ /app/images/
```

Harbor builds this thin layer instead of starting the shared image directly, so
the document's `./images/<file>` links work from `/app`. The sandbox note tells
the agent to open them. The verifier image and the network canary do not change.
`metadata.n_figures` records the number of figures; 0 means the agent had text
only. The model and harness must be able to read image files to use them.

`tdb build` refuses a task when linked figures are missing.
`--allow-missing-figures` builds it with the figures that are there and lists
the task under `tasks_missing_figures` in `tdb-build.json`.

Results of tasks built with figures are not comparable with results of the same
tasks built without them.

## task.toml

- `[task] name = "trialdesignbench/<task_id>"`, version = dataset version.
- `[metadata]`: trial id, task type, question counts, design elements, dataset
  version and digest, template hash, grader source.
- `[agent] timeout_sec = 3600`, `user = "agent"`, `network_mode =
  "allowlist"`, and `allowed_hosts = []` marked `# tdb:agent-allowed-hosts`:
  the allowlist during `agent.run()`, filled by `tdb run` with the model API
  hosts.
- `[environment]`: `docker_image` (omitted when the task has figures or in
  Dockerfile mode), `skills_dir = "/skills"`, cpus and memory,
  `network_mode = "allowlist"`, and `allowed_hosts = []` marked
  `# tdb:environment-allowed-hosts`: the baseline during agent setup, filled
  by `tdb run` with the model API hosts plus any install hosts (see
  [Run](run.md#network-allowlists)).
- `[verifier] environment_mode = "separate"`, `timeout_sec = 1800`.
- `[verifier.env]`: `TDB_JUDGE_MODEL` and the key of the judge model's
  provider as `"${...}"` (`ANTHROPIC_API_KEY` for the default
  `anthropic/` judge model; see [Judge](judge.md#authentication)).
- `[verifier.environment]`: `network_mode = "allowlist"` with only the judge
  provider's API host.
- `artifacts = ["/app/output.json", "/app/output.R", "/logs/agent/trajectory.json"]`.

!!! note "Why the verifier image is built from `tests/Dockerfile`"

    For separate verifiers Harbor does not upload `tests/` at runtime; the
    verifier image must already contain `/tests/test.sh`. A prebuilt
    `[verifier.environment] docker_image` would therefore start without the
    rubrics. Instead, `tests/Dockerfile` is `FROM` the same shared image and
    copies `test.sh` and `rubrics.json` in. The base image is recorded as
    `metadata.verifier_base_image`.

## Grader source

`--grader-source` controls how `test.sh` gets the grader:

| Value | Behavior |
| --- | --- |
| `image` (default) | runs the grader preinstalled in the image; fails if its version differs from the task's |
| `pypi` | `uvx --from trialdesignbench[judge]==<version> tdb grade ...`; adds PyPI hosts to the verifier allowlist |
| `editable` | copies this package's source into `tests/grader/` for local development |

## Dockerfile mode

`--dockerfile` copies the environment Dockerfile and its build context into
`environment/` (and into `tests/` for the verifier) instead of setting
`docker_image`, so Harbor builds the image itself.

## Missing documents

`tdb build` refuses tasks without a source document. `--allow-missing-document`
builds them anyway with a visible placeholder and `metadata.document_missing =
true`. Use it for pipeline smoke tests only; such tasks are not valid for
evaluation.
