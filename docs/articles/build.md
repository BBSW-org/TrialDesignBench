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
    environment/     Empty when using a prebuilt image and the document has
                     no figures; otherwise contains a Dockerfile and images/
    tests/
      Dockerfile     FROM <image> + COPY test.sh rubrics.json
      test.sh        Runs `tdb grade`
      rubrics.json   Hidden rubrics
```

`tdb build` does not generate a `solution/` directory. You can add an oracle
solution to check tasks with Harbor's `oracle` agent.

## Instruction file

Each task's `instruction.md` contains these sections in order:

1. The prompt template (the packaged copy of `template_system_prompt.txt`, or
   the file passed to `--prompt-template`).
2. A sandbox note stating that the container is offline except for the model
   API, R packages are preinstalled, and `install.packages()` and web access
   fail.
3. The question block as JSON (`{"prompt": [...]}` with `null` outputs).
4. The required output paths `/app/output.json` and `/app/output.R`.
5. The source document.

Because official harnesses expose no system prompt slot, the template serves as
the instruction preamble. `instruction.md` omits all rubric text, and the test
suite verifies this.

`tdb build` enforces no size limit on `instruction.md`, so full protocols of
several hundred kilobytes work as expected. `tdb run` delivers the instruction
through an uploaded file because Harbor's exec argument and environment
variable transports fail above 128 KiB (see
[Run](run.md#instruction-delivery)). Model context windows still apply.

## Figures

Protocols often state part of the design only in a figure, such as alpha
passing rules in a multiplicity graph. When `document.md` links to figures
(see [Dataset](dataset.md#import)), `tdb build` copies them to
`environment/images/` and writes `environment/Dockerfile`:

```dockerfile
FROM <image>

COPY --chmod=755 images/ /app/images/
```

Harbor builds this thin layer on top of the shared image so `./images/<file>`
links resolve from `/app`. The sandbox note tells the agent to inspect those
files. The verifier image and network canary stay unchanged.
`metadata.n_figures` records the figure count; 0 means the agent receives text
only. Using the figures requires a model and harness that read image files.

`tdb build` rejects a task if any linked figure is missing. Pass
`--allow-missing-figures` to build with the available figures and record the
task under `tasks_missing_figures` in `tdb-build.json`.

Do not compare scores from tasks built with figures against scores from the
same tasks built without figures.

## Task configuration

Each task's `task.toml` defines these tables:

- `[task]`: `name = "trialdesignbench/<task_id>"` and `version` set to the
  dataset version.
- `[metadata]`: trial ID, task type, question counts, design elements, dataset
  version and digest, template hash, and grader source.
- `[agent]`: `timeout_sec = 3600`, `user = "agent"`, `network_mode =
  "allowlist"`, and `allowed_hosts = []` marked `# tdb:agent-allowed-hosts`.
  `tdb run` fills this allowlist with model API hosts for `agent.run()`.
- `[environment]`: `docker_image` (omitted when the task has figures or in
  Dockerfile mode), `skills_dir = "/skills"`, CPUs and memory, `network_mode =
  "allowlist"`, and `allowed_hosts = []` marked
  `# tdb:environment-allowed-hosts`. `tdb run` fills this baseline allowlist
  with model API hosts plus any setup install hosts (see
  [Run](run.md#network-allowlists)).
- `[verifier]`: `environment_mode = "separate"` and `timeout_sec = 1800`.
- `[verifier.env]`: `TDB_JUDGE_MODEL` and the judge provider's API key variable
  as `"${...}"` (`ANTHROPIC_API_KEY` for the default `anthropic/` judge model;
  see [Judge](judge.md#authentication)).
- `[verifier.environment]`: `network_mode = "allowlist"` allowing only the
  judge provider's API host.
- `artifacts`: `["/app/output.json", "/app/output.R", "/logs/agent/trajectory.json"]`.

!!! note "Why the verifier image builds from `tests/Dockerfile`"

    Harbor does not upload `tests/` at runtime for separate verifiers, so the
    verifier image must already contain `/tests/test.sh`. Starting directly from
    a prebuilt `[verifier.environment] docker_image` would omit the rubrics.
    Instead, `tests/Dockerfile` starts `FROM` the shared image and copies
    `test.sh` and `rubrics.json` into it. `metadata.verifier_base_image`
    records the base image reference.

## Grader source

`--grader-source` sets how `test.sh` obtains the grader:

| Value | Behavior |
| --- | --- |
| `image` (default) | Runs the grader preinstalled in the image; fails if its version differs from the task version |
| `pypi` | Runs `uvx --from trialdesignbench[judge]==<version> tdb grade ...` and adds PyPI hosts to the verifier allowlist |
| `editable` | Copies this package's source into `tests/grader/` for local development |

## Dockerfile mode

Pass `--dockerfile` to copy the environment Dockerfile and build context into
`environment/` (and into `tests/` for the verifier) instead of referencing
`docker_image`, so Harbor builds the image itself.

## Missing documents

`tdb build` rejects tasks without a source document. Pass
`--allow-missing-document` to build them with a visible placeholder and
`metadata.document_missing = true`. Use this flag for pipeline smoke tests
only; tasks without documents are invalid for evaluation.
