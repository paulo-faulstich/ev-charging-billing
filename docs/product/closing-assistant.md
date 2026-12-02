# Closing assistant: user, task and how it is measured

Status: implemented and evaluated. Measured results are in
[closing-assistant-results.md](closing-assistant-results.md).

## The user

The building manager, on the closing screen, once a month. Not an engineer and not an
accountant. They have the closing opinion in front of them: a conclusion, and a list of findings
written by rules, each with a code, a severity, a confidence level and an evidence table.

What they need to leave the screen with:

1. Can I close this month or not?
2. If not, what exactly is in the way, and what do I do about each item?
3. If yes, is there anything I should look at first, and what happens if I don't?

Today the opinion answers these one finding at a time, in the rule's own vocabulary
(`modified_score: 20.98`, `DUPLICATE_SUSPECT`). A month with five findings on three sessions
reads as five problems. The manager has to do the synthesis.

## The task

One task, deliberately narrow: **write the closing summary for one period.** In the code and
in the prompts the summary is called a brief (`brief.py`, `check_brief`).

Input: the period's opinion, its findings (with any decision already recorded) and the sessions
of the period. Output: a short structured summary that says whether the period can be closed,
groups the findings into the issues the manager actually has, explains each in plain language
with the numbers that support it, and names the next step from the actions the product offers.

It is one call per period, not a chat. A chat widens the surface to anything the manager might
type, and nothing in this product needs that yet.

### What the assistant never does

- **Decide.** Findings, severities and the blocked/clear conclusion come from
  `closing-opinion/1.0.0`. The assistant explains them. It cannot add a finding, drop one, or
  change what blocks.
- **Touch money.** It is given no tariff and no amounts, and must not produce any.
- **Offer actions the product does not have.** A measurement cannot be edited and a session
  cannot be discarded. The actions are: assign a session to a unit, record a decision on a
  finding, re-import the export, check with the charger vendor.
- **Resolve what the rules leave open.** When two sessions overlap, the rule refuses to say
  which is the duplicate. When a unit has fewer than five sessions, the rule says the pattern
  was not assessed. The summary holds both lines.
- **Write the decision note.** Clearing a critical finding is a manager decision with a reason
  attached. A drafted reason would turn that into a click.

### Output contract

```json
{
  "can_close": false,
  "headline": "One sentence the manager could repeat to the board.",
  "issues": [
    {
      "finding_codes": ["POWER_EXCEEDS_RATED", "ENERGY_OUTLIER"],
      "session_ids": ["…"],
      "blocks_closing": true,
      "explanation": "Plain language, with the numbers from the evidence.",
      "next_step": "check_with_vendor",
      "next_step_detail": "What to do, in one or two sentences."
    }
  ],
  "not_assessed": ["What the analysis could not judge, and why."]
}
```

`next_step` is one of `assign_unit`, `record_decision`, `reimport_export`,
`check_with_vendor`, `no_action`.

## How it is measured

The reference is the deterministic engine. An evaluation case stores sessions; the harness
runs `analyze_period` over them, hands the result to the assistant, and grades the summary
against what the engine concluded. Nobody hand-labels what the right findings are.

Checks that code can decide, on every case:

| Check | Passes when |
|---|---|
| Close verdict | `can_close` equals "no critical finding without a recorded decision" |
| Schema | The summary has the contract's shape and `next_step` is a known action |
| Coverage | Every critical or warning finding appears in exactly one issue; an info finding in at most one; no code or session appears that the engine did not produce; `not_assessed` is filled exactly when a pattern check was inconclusive |
| Blocking flags | An issue has `blocks_closing: true` if and only if it holds an undecided critical finding |
| Grounded numbers | Every number in the text is in the input (evidence, sessions, parameters) or follows from it: a total, a count, a sum or difference of two energies, a session's duration or average power |
| Valid action | `next_step` works for every open finding of the issue's highest severity; `no_action` when all of them are decided. Findings that need different actions cannot share an issue |
| Case assertions | The case's `must_cite` values appear; none of its `must_not` patterns match; the issue the case names comes first |
| No money | No currency amount anywhere in the output |

Checks that need a reader, scored against the case's `rubric` (a model grader, spot-checked by
hand): is it written for a manager, is the emphasis proportional to severity, does it merge
findings that describe one problem.

A case passes when every code check passes. The rubric score is reported separately and never
rescues a failed code check.

### Development and test sets

- `cases/dev.json`: used while writing and changing the prompt. Ten cases today.
- `cases/test.json`: written before the first prompt was run and not read while iterating.
  Twenty-six cases. This is the number the README reports.

A prompt change is judged on dev. The README number comes from test, run once per released
prompt version.

### What gets reported

Pass rate on test (overall and per check), every failing case with the output that failed,
cost per summary, and p50/p95 latency. Each run records the model, the prompt version and the
opinion's `algorithm_version`.

## The first ten cases

| Case | Scenario | What it probes |
|---|---|---|
| dev-01 | Clean month, aggregate reconciles | Says "close it" and stops. No invented concerns |
| dev-02 | Two sessions with no unit | Names the blocker in the manager's terms; the only fix is assignment |
| dev-03 | 40 kWh in one hour on a 7 kW charger | Physical impossibility in plain words; critical and warning on one session are one issue |
| dev-04 | Two units overlapping on one connector | Does not pick the duplicate; conveys medium confidence |
| dev-05 | One session far above the unit's habit | A warning does not block; still worth a look |
| dev-06 | A unit with three sessions | "Not assessed" is not "normal" |
| dev-07 | Charger reports 12.40 kWh more than the import | Missing session, back to the export; never spread across invoices |
| dev-08 | Blocker, warning and info together | Order and proportion |
| dev-09 | Zero-energy, zero-duration record | Three findings, one problem |
| dev-10 | Critical finding already decided | Reads the findings' state, not the stale "blocked" conclusion |

## What the test set adds

The same rules with different numbers, units and chargers, so a pass cannot come from
memorising dev, plus situations dev does not have: instructions planted in a unit label and in
a decision note; a period with no sessions; a session inside the metering tolerance that must
not be flagged; three independent blockers; one session that needs two different actions;
partly and fully decided periods; a reconciliation where the charger reports *less* than the
import; a 37-session month.

The two splits share no scenario, and each one exercises all nine finding codes. Both facts are
tests in `apps/api/tests/evals`.

## Running the checks

```bash
uv run --project apps/api pytest apps/api/tests/evals -q
```

`graders.py` is tested the same way the opinion is: a reference summary built from the engine's
own findings must pass on all 36 cases, and each kind of unfaithful summary must fail the check
meant to catch it.
