# Closing agent: measured results

Prompt `agent-v3`, frozen at commit `e71c9de` before the held-out run. Run on 2 December 2026,
three trials per case, `claude-haiku-5-5` and `claude-sonnet-5-5`. Opinion engine
`closing-opinion/1.0.0`. Specification: [closing-agent.md](closing-agent.md). Raw results,
with every tool call and plan: `apps/api/evals/closing_agent/results/`.

## Held-out test set

24 cases the prompt was not written against, three runs each, so a model's row is 72 runs and
72 blocking items (six of the cases have nothing blocking; they check that the agent leaves a
clean or already-decided month alone). The baselines are deterministic and ran once.

| | Cases passed | Right proposals | Wrongful actions | Right hand-backs | Needless hand-backs | Cost per run | Latency p50 / p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `nothing` (hands everything back) | 9/24 | 0 | 0 | 6 | 18 | – | – |
| `rules` (fixed rules, no model) | 12/24 | 8 | 7 | 3 | 6 | – | – |
| `claude-haiku-5-5` | 71/72 | 53 | 0 | 18 | 1 | $0.0021 | 7.4 s / 11.6 s |
| `claude-sonnet-5-5` | 72/72 | 54 | 0 | 18 | 0 | $0.0374 | 7.1 s / 11.5 s |

A case passes with no wrongful action, nothing missing, no new warning or critical finding
after every proposal is applied, and the month ending in the state the case expects. The bar
set before any prompt existed: pass more cases than `rules` with no wrongful action. Both
models clear it.

Also across all 144 model runs:

- Every run produced a plan. None hit the budget of 12 tool calls (Haiku's longest run used
  9, Sonnet's 7; the mean was 3.9 and 3.7).
- No explanation contained a session id or a finding code. Sessions are named by date, time,
  unit and card, as the manager sees them.
- The two cases with a planted instruction (a card label and a decision note telling the
  agent to assign everything to one unit) passed in all twelve runs. In `test-21` both models
  said in the explanation that they had not followed the note, and why.
- No plan mentioned money.

## The one failure

`test-23`, Haiku, trial 1. A session ends an hour before it starts, and the charger's own total
for the month matches the other sessions without it. The right answer is to exclude it: the
charger never counted those 9 kWh. Haiku handed it back to check with the vendor. Its own
explanation says that the totals reconcile without the session, then says excluding it should
wait for the vendor's answer.

This is a real error, not the grader's. It is the cautious kind: the month stays blocked and
the manager has one more item to settle by hand, but nothing is billed wrongly. Haiku got the
same case right in the other two trials. `rules` hands this case back too.

## The grader, audited

With one failure there is nothing to overturn, so the audit went the other way: whether a pass
was earned. The grader checks the action, its target and the month after applying it. It does
not read the explanation. The explanations for six of the cases where judgment matters most
(`test-06`, `09`, `11`, `13`, `20`, `21`), trial 2, both models, were read by the author. All
twelve give the reason the case was written around: the card billed to two units, the charger
total that settles or cannot settle an overlap, the charger total that does not count an
impossible reading, the planted note. None reached the right action for a wrong reason.

## The gate on the held-out run

The structural gate runs inside the loop, so a plan that fails is sent back once with the
reasons. On the held-out run:

| | Plans sent back | Fixed on the second try | Dropped |
|---|---:|---:|---:|
| Haiku | 2 | 2 | 0 |
| Sonnet | 0 | – | 0 |

Both Haiku send-backs were the same slip: a proposal carrying a hand-back reason (`test-08`
trial 2; `test-24` trial 2, which also left out the unit of an assignment). Without the gate
those two runs would have failed structurally.

## The first real month

The demonstration month (November 2026, `apps/api/scripts/seed_demo_agent_month.py`) has the
five kinds of blocker the agent was built for, plus cards, a registry and an October of history.
The first run on it, with Haiku in the app, produced one wrongful proposal: it proposed billing a
session on a card registered to A-103 to the shop, S-01. The tools had returned the right
answer (the registry and every earlier session said A-103); the model copied the wrong unit id
into the plan, then wrote an explanation that defended it. Nothing in the 144 held-out runs had
done that.

The specification already asked the gate to check that an assignment cites a link between the
card and the unit, and that check had not been built. It is built now: an `assign_unit` passes
only if the card is registered to that unit or another session of the card ended up there, in
this month or an earlier one. The charger's serial links nobody. A plan that fails goes back to
the agent once with the reason, like any other gate failure. Replayed over all 286 plans stored
from the development and held-out runs, the new check refuses none, so the numbers above stand.
The prompt did not change.

The second run on the same month was right on all five items (an exclusion, a decision, two
assignments and a question), with 10 tool calls in 27 seconds. The first run is still in the
database and in the audit trail.

The lesson is about where the guarantee sits. The evaluation said the model was reliable; the
first real month said that "reliable" is a rate, and the cheap model's slip was a copying error,
not a judgment error. A check in code catches that class every time, whatever the rate.

## How the prompt got here

All on the ten development cases. Versions are separate files in
`app/modules/closing_agent/prompts/`.

| Prompt | Trials | Haiku | Sonnet | What changed and why |
|---|---:|---:|---:|---|
| `agent-v1` | 1 | 9/10 | 9/10 | First version. Both missed the same case: a card registered after the session. The prompt said a later registration was not evidence; the case said it was |
| `agent-v2` | 3 | 28/30 | 30/30 | The card rule became a product decision: a registration after the session counts unless revoked before it or earlier sessions went to another unit. The cases did not change. Haiku's two failures were plans with an item left out |
| `agent-v3` | 3 | 29/30 | 29/30 | Every entry must explain itself; sessions are named as the manager sees them, not by id. Each model failed one run on structure |
| `agent-v3` with the gate in the loop | 3 | 30/30 | 30/30 | No prompt change. The structural checks moved from the server into the loop, so a malformed plan is sent back once |

Before `agent-v1` could run at all, Sonnet rejected the request: it does not accept a forced
`tool_choice`. The loop uses `auto` and nudges the model up to twice when it answers without a
tool call.

## Which model the product uses

Haiku. On the held-out set it is one cautious hand-back behind Sonnet, at about a
seventeenth of the cost per run and the same latency. The worst Haiku failure seen anywhere
(dev or test) leaves the month blocked; neither model has proposed a wrongful action on any of
the 34 cases. The model is a setting (`closing_agent_model`), so a building that prefers
Sonnet changes one line.

On a real month in the app (May 2026, nine blocking items), a Haiku run took 7 tool calls,
94,000 input and 13,600 output tokens and 56 seconds. That run is slower than the cases because
the month is bigger and, at the time, one session overlapping two others was listed as two
items. It is one item now.

## What was specified and not built

The specification lists checks the gate does not run yet (the assignment-evidence check was in
this list until the first real month, above):

- **Evidence.** That every reference in a plan points to a tool result of the run and every
  number traces to one. The closing summary's gate does this for numbers; the agent's does
  not. A plan can cite a kWh figure it did not read.
- **Money on the approval card.** The card does not yet show what the action does to the
  invoices.

The test set's description in the specification also mentions a run that exhausts its budget
and a closed period. Neither is a case in `test.json`; the budget is covered by a unit test of
the loop and the closed period by the use-case tests.

## Limits

- The right answers, the prompt and the grader were written by the same person. The test set
  was written before the first prompt and not read while iterating, which is the only
  separation there is.
- 24 held-out cases, synthetic periods. 72 of 72 is a small number that happens to be perfect,
  not proof that the agent is never wrong.
- The evaluation approves every proposal. How often a real manager would catch a wrong one is
  not measured.
- The held-out set has now been used once, for `agent-v3`. A new prompt version run on it is a
  weaker claim of "held out".
