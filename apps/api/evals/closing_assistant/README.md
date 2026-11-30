# Closing assistant evaluation cases

Specification: [`docs/product/closing-assistant.md`](../../../../docs/product/closing-assistant.md).

A case stores sessions, not findings. `loader.py` runs the real closing opinion over them, so
the ground truth of each case is whatever `analyze_period` concludes.

| File | Use |
|---|---|
| `cases/dev.json` | Iterating on the prompt |
| `cases/test.json` | Held out: written before the first prompt, not read while iterating |
| `loader.py` | Builds the context the assistant reads and the truth it is graded against |
| `graders.py` | Code checks on a brief: `grade(case, brief)` |
| `prompts/v1.md` | The system prompt, versioned by file |
| `run.py` | Runs a split against a model, grades it, records cost and latency |
| `rubric.py` | A model judge for what code cannot check: five criteria, with reasons |
| `api.py` | The one call to the Messages API both of them use |
| `baseline.py` | A brief with no model behind it, as the floor to beat |
| `models.json` | Prices used to compute cost, with source and date |
| `results/` | One file per run: every brief, every failed check |

Fields of a case:

- `sessions`: `key`, `unit` (label, or `null` for unassigned), `start`, `end`, `kwh`.
- `aggregate_kwh`: the charger's own total for the period, when the case has one.
- `resolutions`: decisions already recorded on a finding (`code`, `session`, `by`, `note`).
- `expected.conclusion`, `expected.codes`, `expected.can_close`: what the engine must conclude.
  `tests/evals/test_closing_assistant_cases.py` fails if a case and the engine disagree.
- `expected.must_cite`, `expected.must_not`, `expected.next_step`, `expected.first_finding`:
  assertions on the assistant's brief. `must_not` entries are case-insensitive regular
  expressions.
- `expected.rubric`: what a reader should find in a good brief.

```bash
uv run --project apps/api pytest apps/api/tests/evals -q
```

## Running a model

```bash
cd apps/api
uv run python -m evals.closing_assistant.run --split dev                            # no-model baseline
export ANTHROPIC_API_KEY=...
uv run python -m evals.closing_assistant.run --split dev --model claude-haiku-5-5
uv run python -m evals.closing_assistant.run --split dev --model claude-sonnet-5-5
```

The test split runs only with `--held-out`, once per released prompt version.

## Judging a run on the rubric

```bash
uv run python -m evals.closing_assistant.rubric evals/closing_assistant/results/dev-v2-claude-haiku-5-5.json
uv run python -m evals.closing_assistant.rubric evals/closing_assistant/results/dev-template.json
uv run python -m evals.closing_assistant.rubric --review evals/closing_assistant/results/dev-v2-claude-haiku-5-5.json > review.md
```

The first two call the judge (`claude-opus-5-5` by default) and write its verdicts into the run
file. The third prints a sheet for a person to mark agreement with the judge; it makes no calls.

A grader fix is applied to saved briefs with `run --regrade FILE`, never by sampling the model
again.
