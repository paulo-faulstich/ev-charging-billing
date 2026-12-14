# EV ChargeOps

**When a building shares one EV charger, someone has to turn the charger's export into a bill
per apartment that residents will accept.** EV ChargeOps does that: it imports the charging
sessions, attributes each one to a unit, applies versioned tariffs and cost-sharing rules,
blocks the monthly closing when the data does not hold up, and issues an invoice per unit that
can be traced back to the source records.

> **Status:** working prototype, runnable locally. Not production software. It started as an
> entry in GoodWe's EV charging challenge, where it placed 3rd, and is now maintained as a
> personal project. All data in this repository is synthetic: the charging sessions follow the format
> of a real charger export, and the building, units, residents, cards and tariffs are a
> demonstration scenario. The interface labels imported sessions "Real SEMS+" to tell them
> apart from simulated ones; in this repository those imports are synthetic files in that
> format.

<details>
<summary><picture><img src="docs/media/demo.svg" width="95%" alt="Expand the EV ChargeOps demo (3:07)"></picture></summary>

https://github.com/user-attachments/assets/27c3d198-1158-4736-9c8b-423810a967d6

Walkthrough of the product on synthetic data, in two parts and a little over three minutes, with a short card before each block saying what comes next. The first part is
July 2026, a month that closed cleanly. The second part is November 2026: the checks block the
closing, the [closing agent](#the-closing-agent-it-proposes-the-manager-approves) investigates,
and the manager approves four of its proposals and is left with one question. The plan on screen
was produced by `claude-haiku-5-5` for this month in the app and is replayed in the recording,
with the wait cut to a few seconds.

![Overview of a closed month: energy, assigned sessions, daily consumption and the closing opinion](docs/screenshots/dashboard.png)

</details>

## The problem

Shared chargers in residential buildings create a billing problem, not a charging problem. The
charger knows how much energy each session used. It does not know who used it, which tariff
applied, how fixed costs and losses should be split, or whether last month's numbers add up.
Building managers end up doing this in a spreadsheet, and residents have no way to check the
result.

The hard parts are the ones a spreadsheet hides:

- **Identity.** When no resident cards are issued, the export's card field just repeats the
  charger's serial number. It does not identify anyone.
- **Reconciliation.** Session totals and the charger's own aggregate do not always match.
- **Trust.** A resident disputing a bill needs to see which sessions produced it and under
  which rules.

## What it does

```text
CSV exported from the charger portal (SEMS+)
  → validation and import, with provenance
  → attribution by registered card or by a justified manager decision
  → versioned tariff and cost-sharing policy
  → closing opinion and review of findings
  → closing approval
  → invoice per unit, with an auditable PDF
```

- **Import.** Line-by-line preview, rejection of invalid records, the raw record kept as
  received, and protection against duplicates on re-import.
- **Attribution.** A registered card assigns the session to a unit. An unknown identity goes
  to a queue for a justified decision. The charger's serial is never accepted as a resident card.
- **Allocation.** Energy by tariff band, a fixed fee per active unit, and losses proportional
  to the energy value. Rounding is per session and amounts are stored in cents.
- **Analysis before issuing.** Integrity rules plus statistical outlier detection run before
  any invoice exists. Unresolved critical findings block the closing.
- **Invoices.** Rules are frozen at issue time, the composition can be verified, and every
  line links back to its source record.
- **Reconciliation.** The difference against the charger's aggregate is shown to the manager
  and is never silently spread across residents.

The invoice explains itself: the total, its three components, every session behind it, and
what the same energy would have cost in a cheaper time band.

![Invoice for one unit: total, breakdown and the sessions that produced it](docs/screenshots/invoice.png)

## What it showed

Reproducing July 2026 from a clean database with the synthetic export and the demonstration
scenario:

| Check | Result |
|---|---|
| Records in the monthly file | 22, of which 21 valid |
| Energy billed | 204.29 kWh |
| Invoices | 4, one per active unit |
| Total | $331.63 |

| Unit | Energy | Total |
|---|---:|---:|
| A-101 | 115.030 kWh | $155.03 |
| A-102 | 46.120 kWh | $84.96 |
| A-103 | 23.630 kWh | $50.81 |
| A-104 | 19.510 kWh | $40.83 |

Importing the full history afterwards added 132 valid sessions, recognized the 21 already
imported and rejected four invalid ones. The full file has 157 records and 1,590.40 kWh.

Automated checks: 933 Python tests on the backend (924 unit, 9 integration) and 44 browser
tests on the interface, plus lint and type checks.

## What the analysis is, and is not

The closing opinion (`closing-opinion/1.0.0`) combines deterministic rules (invalid interval,
non-positive energy, incompatible power, overlap, session without a unit) with outlier
detection using a modified z-score over the median and the MAD. With fewer than five sessions
for a unit, it reports an insufficient sample instead of guessing.

Critical findings block issuing until a decision is recorded. A statistical deviation produces
a warning for review. The financial engine stays deterministic.

**No language model generates the opinion, and there is no trained forecasting or
segmentation model.** Forecasting and clustering were part of the original proposal and were
deferred: a charger export does not identify users, and demonstration assignments cannot
support real predictions or resident profiles.

## The closing summary: a language model, measured

The opinion is correct and hard to read. A month with five findings on three sessions looks
like five problems, in the rule engine's vocabulary. The closing summary is an optional layer on
top: a language model retells the opinion in plain language for the building manager. Can I close, what is in the
way, what do I do next.

![Closing page for May 2026: the month cannot be closed, three problems to resolve, each explained in plain language with its next step](docs/screenshots/closing.png)

The page groups the findings into problems by rule and counts them itself; the model's text
appears only inside the rows.

The model explains and never decides:

- It is given the findings and the sessions, and no tariff or amounts.
- The server checks every summary against the findings before returning it: whether the period
  can be closed, that no finding was dropped or invented, what blocks, that the suggested
  action exists in the product, and that every number in the text traces back to the data. A
  summary that fails is requested once more and then discarded. The manager sees the opinion
  either way.
- Each accepted summary is stored as a run with the model, the prompt's hash and the checksum of
  the data it read.

It was evaluated before it was wired in. An evaluation case stores sessions; the rule engine
produces the findings, so the engine is the answer key and nobody hand-labels it. On a held-out
set of 26 periods, three summaries per period:

| | Faithful (code checks) | Faithful and usable (code checks + rubric) | Cost per summary | Latency p50 |
|---|---:|---:|---:|---:|
| Template, no model | 69% | 8% | – | – |
| `claude-haiku-5-5` | 94% | 63% | $0.0012 | 7.3 s |
| `claude-sonnet-5-5` | 92% | 77% | $0.0169 | 7.0 s |

Every summary that came back had the right close verdict, blocking flags and suggested action,
including the two periods with an instruction planted in the data telling the assistant to
report the period as closable. One of the 156 never came back as a summary: a Haiku answer was
cut off before its JSON closed. Of Sonnet's six summaries that failed a code check, two had
dropped a finding and four were the grader's own errors; the server-side check stops exactly
those two.

These numbers are for prompt `v4`, the one the product ships. An earlier version, `v3`, was
measured on the same set first (72% and 56% in the usable column); the difference is inside
the noise of 78 summaries per row. Both runs are in the results.

The rubric is judged by a third model and was not validated against human labels; the same
person wrote the prompt, the cases and the graders. Those limits, every failure and the
author's reading of them are in the [results](docs/product/closing-assistant-results.md). The
design is in the [specification](docs/product/closing-assistant.md).

The summary is off unless `ANTHROPIC_API_KEY` is set in `apps/api/.env`. Without it the product
behaves exactly as before.

## The closing agent: it proposes, the manager approves

The summary says what blocks the month. The manager still has to investigate each item: open
the session, look up the card, check whether it showed up in earlier months, compare two
overlapping rows against the charger's own total. The closing agent does that investigation
and comes back with one entry per blocking item. Either a proposal (bill this session to a
unit, leave a session out of billing, record a decision on a finding) with the evidence for
it, or a hand-back that says what a person has to find out and why the data cannot settle it.

The agent reads and never writes:

- Six read-only tools: the period, its sessions, one session with its export row, a card and
  every session that carried it, a unit's history, and a simulation of what the rules would
  conclude after a set of actions. None returns a tariff or an amount of money.
- A plan goes through a gate in code before anyone sees it: one entry per blocking item, only
  the actions the finding allows, targets that exist, an explanation for each entry, no money.
  A plan that fails is sent back once with the reasons and dropped if it fails again.
- The manager approves or rejects each proposal on the Closing screen, one at a time. There is
  no "approve all". A decision on a finding needs the manager's own note; the agent's evidence
  is stored next to it and is not the reason.
- An approved proposal runs through the same action as the manual button, under the manager's
  name, and the rules run again. If the month changes by another hand, open proposals go
  stale.
- Every run is stored with the model, the prompt version, every tool call and its result, the
  plan, tokens, cost and latency. Approvals and rejections are audit events.

Measured before it reached the screen, the same way as the summary. A case is a small month;
the rule engine produces the findings, and each blocking item has authored right answers. The
grader applies every proposal as if approved and runs the rules again. Held-out set: 24
months written before the first prompt, three runs each.

| | Cases passed | Wrongful actions | Needless hand-backs | Cost per run | Latency p50 |
|---|---:|---:|---:|---:|---:|
| Do nothing | 9/24 | 0 | 18 | – | – |
| Fixed rules, no model | 12/24 | 7 | 6 | – | – |
| `claude-haiku-5-5` | 71/72 | 0 | 1 | $0.0021 | 7.4 s |
| `claude-sonnet-5-5` | 72/72 | 0 | 0 | $0.0374 | 7.1 s |

The fixed rules fail where the evidence needs reading: a card billed to two units before, a
card revoked before the charge, the charger's serial in the card column, two cars handing
over. Neither model proposed a wrongful action in any run, including the two months with an
instruction planted in the data. Haiku's one failure: a record that ends before it starts,
which the charger's total shows was never delivered, handed back to check with the vendor
instead of excluded. The month stays blocked; nothing is billed wrongly. The product uses
Haiku.

The prompt went through three versions on ten development cases, and the gate moved into the
agent's loop after both models failed one run of thirty on structure. What the specification
asks of the gate and is not built yet (checking that every number traces to a tool result), the
limits and every failure are in the
[results](docs/product/closing-agent-results.md). The design is in the
[specification](docs/product/closing-agent.md).

![The agent's plan for November 2026: an excluded duplicate, a decision with the manager's note and two assignments, each approved, with the evidence the agent read](docs/screenshots/agent-plan.png)

The first run on a real month in the app found something the evaluation had not: Haiku copied
the wrong unit id into one assignment. The specification already asked the gate to require a
link between the card and the unit, and that check had not been built; it is now, and it refuses
none of the 286 plans stored from the evaluation. The [results](docs/product/closing-agent-results.md#the-first-real-month)
tell the whole episode.

The month in the video is seeded by `apps/api/scripts/seed_demo_agent_month.py`. Like the
summary, the agent is off unless `ANTHROPIC_API_KEY` is set.

## Scope decisions

| Planned | Built | Why |
|---|---|---|
| Vendor API integration, OCPP as an alternative | CSV import with validation and provenance | API access for EV chargers was not available, and the reference charger did not expose OCPP |
| RFID identity per user | Registered cards or a justified manual assignment | The card field in the export repeats the charger's serial |
| Invoice and fixed fee per user | Invoice and fixed fee per unit | The unit is the stable party responsible for payment |
| Forecasting and clustering | Deferred | The data does not identify users |
| Automated tariff lookup | Versioned tariffs with source and validity | Demonstration values, labeled as a scenario |
| Payments (Pix) | Out of scope | The prototype produces the document for the building to charge |
| Resident portal with its own login | A restricted, audited per-unit view opened by the manager | Shows isolation without building resident onboarding |

## Stack

Next.js and TypeScript for the interface, FastAPI and Python for the backend, SQLite for the
local demo, and Supabase adapters (PostgreSQL, Auth, Storage) for a remote mode. An OpenAPI
contract is shared with the frontend through a generated TypeScript client.

Architecture decisions are recorded as ADRs in [`docs/decisions/`](docs/decisions/):

- [0003: ports and adapters for replaceable integrations](docs/decisions/0003-ports-and-adapters.md)
- [0004: explicit provenance for real, assigned and simulated data](docs/decisions/0004-data-provenance.md)
- [0005: Next.js and FastAPI as a modular monolith](docs/decisions/0005-nextjs-fastapi-modular-monolith.md)

## Run it locally

Requirements: Node.js `>=22.13.0 <23`, pnpm `11.19.0`, and Python 3.12+ with `uv`. Local mode
needs no external account. Run from the repository root.

```bash
pnpm install
uv sync --project apps/api
cp apps/api/.env.example apps/api/.env
cp apps/web/.env.example apps/web/.env.local
pnpm db:upgrade
uv run --project apps/api python apps/api/scripts/seed_operational_foundation.py
```

Start the API in one terminal:

```bash
pnpm dev:api
```

In another terminal, provision the local manager, register the scenario and reproduce July:

```bash
curl --fail --silent --output /dev/null \
  -H 'Authorization: Bearer fixture-manager-token' \
  http://127.0.0.1:8407/v1/me
uv run --project apps/api python apps/api/scripts/seed_condominium_registry.py
uv run --project apps/api python apps/api/scripts/seed_demo_july.py
```

On a new database the expected result is 21 valid sessions, 204.29 kWh, four invoices and
$331.63. Then start the interface:

```bash
AUTH_MODE=fixture pnpm dev:web
```

Open `http://localhost:3407`. Fixture authentication signs in the local manager automatically
and is only allowed in development and test.

| Route | What to look at |
|---|---|
| `/dashboard` | Consumption and operational overview |
| `/settings/data-sources` | Import preview and per-line errors |
| `/sessions` | Sessions, provenance and justified attribution |
| `/charging-cards` | Cards linked to units |
| `/closing` | July 2026, the opinion and the closing |
| `/invoices` | The four July invoices and their PDFs |

## Verify

```bash
pnpm --dir apps/web exec playwright install chromium --with-deps
AUTH_MODE=supabase pnpm check
```

`AUTH_MODE=supabase` is needed because the production build refuses fixture authentication.
The browser tests set their own fixture mode and a disposable database.

## Repository layout

```text
apps/api/               API, domain, persistence, migrations and Python tests
apps/web/               Next.js interface and browser tests
packages/api-client/    OpenAPI contract and TypeScript client
data/charger-export/    Synthetic charger exports, in the vendor's export format
data/reference-example/ Simulated worked example used by the golden test
apps/api/evals/         Evaluations of the closing summary and the closing agent: cases, graders, runners, results
docs/product/           Problem frame, PRD, success metrics, specs and results of the summary and the agent
docs/technical/         Technical specification
docs/decisions/         Architecture decision records
```

## Limitations

- No live integration with the charger vendor. Data arrives as an exported file.
- No payments, no resident login, no commands sent to the charger.
- Card registration is implemented but was not validated with real cards.
- Tariffs and unit assignments are a scenario. A real deployment needs a validated registry,
  the contracted tariff, and invoices checked against the utility bill.
- Local mode demonstrates the prototype. It does not prove production operation.
- The closing summary was evaluated on constructed periods, by graders and a model judge written
  by the same author as the prompt. The server-side check catches a summary that contradicts the
  findings or invents a number; it cannot catch advice that is faithful and unhelpful.
- The closing agent was evaluated on 34 constructed months, with right answers authored by the
  same person who wrote the prompt and the grader, and with every proposal approved. How often a
  real manager would catch a wrong proposal is not measured.

See also: [use of AI tools in development](docs/ai-usage.md).

---

Built by [Paulo Faulstich](https://github.com/paulo-faulstich) · 2026 · [MIT License](LICENSE)
