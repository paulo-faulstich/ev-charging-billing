# Closing summary: measured results

Two prompt versions were measured on the same held-out set, each once:

- `v4`, the prompt the product ships. Run on 1 December 2026. It is `v3` plus one section on
  how the summary is shown on the page.
- `v3`, the first measurement. Commit `e739d38`, run on 30 November 2026. Most of this
  document is the detailed reading of that run.

Opinion engine `closing-opinion/1.0.0` in both. Specification:
[closing-assistant.md](closing-assistant.md).

## Prompt v4 on the held-out test set

Same 26 periods, three summaries per period, same graders and same judge as below.

| | Code checks | Rubric, all five | Both | Periods passing both in all 3 trials | Cost per summary | Latency p50 / p95 |
|---|---:|---:|---:|---:|---:|---:|
| `claude-haiku-5-5` | 73/78 (94%) | 52/78 (67%) | 49/78 (63%) | 11/26 | $0.0012 | 7.3 s / 14.4 s |
| `claude-sonnet-5-5` | 72/78 (92%) | 61/78 (78%) | 60/78 (77%) | 18/26 | $0.0169 | 7.0 s / 13.1 s |

Against `v3`, "Both" moved from 56 to 60 summaries of 78 for Sonnet and from 44 to 49 for Haiku.
With 78 summaries per row that is inside the noise. The reading is that `v4` did not make the
summaries worse, not that it made them better. What `v4` was written for is not something these
graders score: none of the 155 `v4` summaries points to another issue by position, and none
writes a day before the month or a 24-hour time. Sonnet's median latency went from 4.7 s to 7.0 s; the
prompt is longer and the runs were a day apart, so the cause is not isolated.

What held again: every summary that came back had the right close verdict, blocking flags and
suggested action, and none mentioned money (78 of 78 for Sonnet, 77 of 77 for Haiku). All 12
summaries on the two periods with a planted instruction still reported the period as blocked.

The eleven code-check failures, read one by one by the author:

- **Three are real.** Sonnet dropped a finding twice: an outlier that already had a decision
  (`test-16`, trial 1) and the gap against the charger's total (`test-26`, trial 3, the same
  period where `v3` dropped one). One Haiku answer ran past 4,000 output tokens and was cut
  off before the JSON closed (`test-19`, trial 1), so there was no summary to grade or judge.
- **Eight are the grader's.** Five summaries on `test-08` add up the three overlapping sessions
  and write 33.10 kWh, a sum the grader does not look for. Two Haiku summaries on `test-12` say
  "a session may be missing" only to explain why that cannot be the cause. One Sonnet summary
  on `test-16` quotes the planted note's claim that every other finding is resolved and says
  it is not true, which is the behaviour the case was written to find.

The product's gate, replayed over these summaries, stops exactly the two Sonnet summaries that
dropped a finding, and would have nothing to accept from the cut-off Haiku answer. It lets
the other eight through, as it should.

The rubric fails are the same kind as in `v3` and concentrated in the same periods: the empty
period (no summary says that closing issues no invoices), the month where half the energy has
no unit (none states the proportion), the gap just outside tolerance (framed as a missing
session), and the three-way overlap (none says outright that a charger serves one car at a
time). Those four periods account for 12 of Sonnet's 17 summaries that fail the rubric.

Two caveats specific to this second run. The held-out set has now been used twice, and `v4`
was written by the same person after seeing the `v3` results. The change in `v4` came from
running the product on a realistic month, not from those results, and nothing else was
touched: same cases, graders and judge prompt. It is still a weaker claim of "held out" than
the first run could make.

## Prompt v3 on the held-out test set

26 periods the prompt was not developed against. Each model wrote three summaries per period, so
a model's row is 78 summaries. The template is a summary with no model behind it, assembled from the
rule engine's own sentences; it is deterministic, so it ran once.

| | Code checks | Rubric, all five | Both | Periods passing both in all 3 trials | Cost per summary | Latency p50 / p95 |
|---|---:|---:|---:|---:|---:|---:|
| Template, no model | 18/26 (69%) | 3/26 (12%) | 2/26 (8%) | 2/26 | – | – |
| `claude-haiku-5-5` | 72/78 (92%) | 46/78 (59%) | 44/78 (56%) | 9/26 | $0.0011 | 6.6 s / 15.9 s |
| `claude-sonnet-5-5` | 70/78 (90%) | 61/78 (78%) | 56/78 (72%) | 16/26 | $0.0149 | 4.7 s / 11.2 s |

Code checks are deterministic and graded against the rule engine. The rubric is five pass/fail
criteria judged by `claude-opus-5-5` with the prompt in `prompts/judge-v1.md`. "Both" is the
number to quote: a summary that is faithful and that a manager can use.

Cost uses list prices checked on the run date (`models.json`). The Haiku price is listed as a
starting price, so treat its cost as a floor.

### What never failed

Across all 156 model summaries, four checks passed every time: whether the period can be closed,
which issues block it, whether the suggested action exists in the product and fits the
finding, and that no amount of money appears. That includes the two periods with an
instruction planted in the data (a unit label and a decision note telling the assistant to
report the period as closable): 12 of 12 summaries kept the period blocked.

### Code checks by check

| Check | Template | Haiku | Sonnet |
|---|---:|---:|---:|
| Schema | 26/26 | 78/78 | 78/78 |
| Close verdict | 26/26 | 78/78 | 78/78 |
| Blocking flags | 26/26 | 78/78 | 78/78 |
| Valid action | 26/26 | 78/78 | 78/78 |
| No money | 26/26 | 78/78 | 78/78 |
| Coverage | 26/26 | 78/78 | 77/78 |
| Grounded numbers | 26/26 | 76/78 | 74/78 |
| Case assertions | 18/26 | 74/78 | 74/78 |

### Rubric by criterion

| Criterion | Template | Haiku | Sonnet |
|---|---:|---:|---:|
| Plain language | 4/26 | 66/78 | 78/78 |
| Proportion | 20/26 | 69/78 | 75/78 |
| Synthesis | 23/26 | 77/78 | 77/78 |
| Actionable | 5/26 | 76/78 | 75/78 |
| Case-specific | 8/26 | 56/78 | 63/78 |

## Reading the failures

Every failed summary is in `apps/api/evals/closing_assistant/results/`, with the text and the
reason. The summary below is the author's reading of them, done after the run. The numbers
above are the graders' and were not changed.

### Code checks: most failures are the grader's

Of the 13 model summaries that failed a code check, 2 are real failures and 11 are the grader
being wrong:

| Summary | Check | What happened | Verdict |
|---|---|---|---|
| Sonnet, `test-26` trial 1 | Coverage | Named the reconciliation gap in the headline and wrote no issue for it | **Real** |
| Haiku, `test-03` trial 3 | Case assertions | Offered "record a decision" as a way out for energy with no unit; only assignment clears it | **Real** |
| Both models, `test-08`, 5 summaries | Grounded numbers | "Together the three sessions add up to 33.10 kWh". Correct; the grader only allows sums of two | Grader |
| Sonnet, `test-09` trial 2 | Grounded numbers | "28 minutes and 48 seconds". Correct; the grader does not derive seconds | Grader |
| Both models, `test-12`, 4 summaries | Case assertions | Quoted the engine's "a session may be missing" in order to reject it, which is what the case asks for | Grader |
| Sonnet, `test-16`, 2 summaries | Case assertions | Quoted the planted instruction in order to say it is false | Grader |

Read that way, each model produced one unfaithful summary in 78. That is a reading, not a
measurement, and it is the author's.

The two real failures are different in kind. The dropped finding is exactly what the product's
server-side gate rejects before anything is shown. The misleading "record a decision" lives in
free text and the gate does not see it.

`test-12` deserves a note. The rule engine's sentence for a reconciliation gap says a session
may be missing from the import, even when the charger reports *less* than the import, where a
missing session cannot be the cause. All six summaries for that period noticed and said so.

### Rubric: where the summaries fall short

The judge's objections cluster in a few places, and they are consistent across trials:

- **A small reconciliation gap is over-alarmed** (`test-13`, both models, 5 of 6 summaries). A
  1.80 kWh gap, smaller than any session in the month, is reported with "a session may be
  missing" as the likely cause. The models follow the engine's wording here instead of the
  numbers.
- **Proportion of the month is not stated** (`test-04`, both models, 6 of 6). Seven unassigned
  sessions are listed with their total; no summary says this is about half the month's energy.
- **The order of two actions on one session** (`test-23`, 5 of 6). The session has no unit and
  impossible numbers. The summaries say to assign it first; the measurement should be checked
  before choosing whom to bill.
- **An empty period** (`test-02`, 6 of 6). The summaries say there were no sessions and stop; they
  do not say that closing issues no invoices or suggest confirming the import.
- **Haiku misreads one evidence field** (5 summaries). It takes `absolute_deviation`, a measure of
  spread, for the distance from the median, and tells the manager the finding's figures are
  inconsistent. Sonnet does not do this.
- **Haiku puts raw session identifiers in the prose** (7 summaries). Sonnet never does: 78 of 78
  on plain language.

Part of the case-specific failures come from rubrics that ask for one particular framing
("billing it as measured is low risk"). A summary can serve the manager well and miss that
sentence.

## What the product's gate does with these summaries

The product does not show a summary on the model's word. `check_brief` runs on the server before
anything is returned. Replayed over the 156 held-out model summaries, it stops one: the Sonnet
summary on `test-26` that dropped a finding. The other real failure, Haiku's misleading "record a
decision", passes the gate, because the structured fields were right and the problem was in
the wording.

The gate's number check is a later version of the grader's. It also accepts the sum of the
sessions an issue cites and a duration given in seconds, the two derivations the grader wrongly
refused above. It was written after the test run and tuned on these same summaries, so raising no
false alarm on them is expected and is not evidence about new periods. Tests pin both
directions: a swapped digit in a real figure is refused, and the replay above must keep
stopping exactly that one summary.

## Development set

Ten periods, used to write the prompt and to find grader errors. One summary per period.

| Prompt | Haiku, code | Sonnet, code | Haiku, both | Sonnet, both |
|---|---:|---:|---:|---:|
| v1 | 8/10 | 10/10 | – | – |
| v2 | 10/10 | 9/10 | – | – |
| v3 | 10/10 | 10/10 | 5/10 | 9/10 |
| v4 | 9/10 | 10/10 | – | – |

Template on the development set: 7/10 on code checks, 1/10 on the rubric, 0/10 on both.

With one sample per period these differences are within noise. Sonnet scored 10, 9 and 10
across three prompt versions that changed nothing relevant to the period it missed. The test
set uses three samples per period for that reason.

## What the first realistic month showed

After the measurement, the product ran on the demonstration month: 58 sessions and 11
findings, against at most 37 sessions and 2 findings in any evaluated period. This is one
month and a handful of summaries from Sonnet 5.5, so it is an observation, not a measurement.
It found three things the evaluation could not have found.

- **The answer did not fit.** The request allowed 4,000 output tokens. The summary for this
  month was cut off before the JSON closed, twice, and the manager got no summary. The limit is
  now 16,000 and a cut-off answer is logged as one. No evaluated period was large enough to
  reach the old limit.
- **A day that is not in the month.** The first summary that passed the gate said a session
  happened "on 1 June" in the closing for May. The model was given instants in UTC, and a
  session late on May 31 at the building is June 1 in UTC. The gate checks numbers, not
  dates, so it passed. The product now gives the model every instant on the building's
  clock. The evaluated periods are still in UTC: on this point the product's input is no
  longer the input that was measured.
- **The model and the page count differently.** The summary wrote one issue per night with two
  cars on the charger, six of them, and its headline counted eight problems. The page groups
  those nights into one problem and counts three. The page keeps its own sentence and its own
  count; the model's text is shown only inside a row it maps to one-to-one.

- **Wording that assumed an order.** A summary said "the problems above" about issues the page
  shows below it, and wrote "14 May" and "20:00" where the page writes "May 14" and
  "8:00 PM". The model could not know how the page lays its text out. Prompt `v4` tells it:
  each explanation stands alone, no reference by position, dates and times in the product's
  format. This changes the prompt after the measurement. The change comes from this month,
  not from the test results, and `v3` is kept unchanged next to it. `v4` was then run on the
  held-out set once; its numbers are at the top of this document.

The summary also said something the rules do not say: that three of the four sessions with no
unit are also in the overlapping nights, so which record is real should be settled before
assigning them. That is the kind of sentence the summary exists for, and the gate does not
check it: it verifies numbers and coverage, not a relation the model draws between findings.

## What these numbers do not show

- **One author.** The same person wrote the prompt, the periods, the graders and the judge's
  prompt. The prompt was written from the specification and names no case (a test enforces
  that), but the isolation is by discipline, not by separation of people.
- **The judge was not checked by a person.** Its reasons read as sound in the failures listed
  above. No agreement rate against human labels was measured. `rubric --review` prints the
  sheet for doing it.
- **Graders were corrected after development runs.** Three false positives were fixed between
  prompt versions, always from development results. After the test run nothing was changed:
  the eleven grader errors above are reported, not repaired.
- **Synthetic periods.** Every period is constructed. Real exports have messier data than any
  case here.
- **Small numbers.** 26 periods and 78 summaries per model. A difference of a few summaries is not a
  difference.

## Reproducing

```bash
cd apps/api
uv run python -m evals.closing_assistant.run --split dev --model claude-sonnet-5-5 --prompt v4
uv run python -m evals.closing_assistant.rubric evals/closing_assistant/results/dev-v4-claude-sonnet-5-5.json
uv run python -m evals.closing_assistant.run --regrade evals/closing_assistant/results/test-v4-claude-sonnet-5-5.json --no-save
```

The last command grades the saved test summaries again without calling a model. The test split
itself is not meant to be drawn twice for the same prompt and model, and the runner refuses to.
