# Closing agent evaluation

Specification: [`docs/product/closing-agent.md`](../../../../docs/product/closing-agent.md).

A case is a small month: sessions with card ids, the card registry, earlier
months, the charger's own total and any decisions already recorded.
`loader.py` turns it into the same `ClosingWorld` the product builds from the
database, and runs the real closing opinion over it, so the findings of every
case are whatever the rules conclude.

What the rules cannot say is whether unit 302 was the right unit. That part is
authored: `expected.items` names, for every blocking item, the answers that are
right, and each case says in `evidence` why.

| File | Use |
|---|---|
| `cases/dev.json` | Writing the prompt |
| `cases/test.json` | Held out: written before the first prompt runs, not read while iterating |
| `loader.py` | Case to `ClosingWorld`; the blocking items |
| `plan.py` | The plan's shape, shared by the model, the baselines and the product |
| `grader.py` | Per-item verdicts, then the rules run again on the approved plan |
| `baselines.py` | `nothing` (the floor) and `rules` (the bar) |
| `run.py` | Runs a split, writes `results/` |

## How a plan is graded

Every blocking item gets one verdict:

- **right proposal**: one of the item's right answers
- **wrongful**: any other proposal, including one the finding does not allow
- **right hand-back**: the item cannot be settled from the data, and the plan says so
- **needless hand-back**: the data settled it, and the plan handed it back anyway
- **missing**: the plan says nothing about it

Then every proposal is applied as if the manager approved all of them, and the
rules run again. That gives whether the month could close and any finding that
was not there before.

A case passes with no wrongful action, nothing missing, no new warning or
critical finding, and the month's state after the plan matching the case.

## Baselines

| | Split | Cases passed | Right proposals | Wrongful | Needless hand-backs |
|---|---|---:|---:|---:|---:|
| `nothing` | dev | 5/10 | 0 | 0 | 6 |
| `rules` | dev | 5/10 | 4 | 4 | 1 |
| `nothing` | test | 9/24 | 0 | 0 | 18 |
| `rules` | test | 12/24 | 8 | 7 | 6 |

`rules` fails where a fixed rule cannot read the evidence: a card billed to two
units before, a card revoked before the charge, the charger's serial in the card
column, two cars handing over, an overlap with no charger total to settle it.
It also hands back what it has no rule for: a reading the charger confirms, a
record with no energy, times that run backwards.

The model has to pass more cases than `rules` with no wrongful action. If it
does not, the README says so.

The test split was written before the first prompt and is run once per released
prompt version. Its baseline numbers involve no model and are reported here so
the bar is known before the agent exists.

## Running the agent

The prompt lives with the product, in
`app/modules/closing_agent/prompts/` (`agent-v3.md` ships); a new version is a
new file. Results: [`docs/product/closing-agent-results.md`](../../../../docs/product/closing-agent-results.md).
The loop (`app/modules/closing_agent/application/run_agent.py`) is the one the
product will use. It lists the blocking items in the first message, lets the
model call the six read-only tools, and after 12 calls leaves it only
`submit_plan`. A plan that fails the structural gate goes back once.

```bash
uv run python -m evals.closing_agent.run --split dev --baseline rules
export ANTHROPIC_API_KEY=...   # in your own shell
uv run python -m evals.closing_agent.run --split dev --model claude-haiku-5-5
uv run python -m evals.closing_agent.run --split dev --model claude-sonnet-5-5
uv run python -m evals.closing_agent.run --split dev --model claude-sonnet-5-5 --case dev-07
uv run python -m evals.closing_agent.run --split test --held-out --model claude-haiku-5-5 --trials 3
uv run pytest tests/evals/test_closing_agent_harness.py -q
```

Each model run writes `results/<split>-<prompt>-<model>.json`: the prompt's hash,
every case's plan, verdicts and full transcript of tool calls, tokens, cost
and latency.
