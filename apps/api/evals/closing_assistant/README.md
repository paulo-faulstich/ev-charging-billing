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
