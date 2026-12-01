"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import {
  ApiError,
  closeBillingPeriod,
  decideFinding,
  listFindings,
  generateClosingOpinion,
  getBillingPeriodReadiness,
  listBillingPeriods,
  listInvoices,
  openBillingPeriod,
  readClosingBrief,
  writeClosingBrief,
  type BillingPeriodResponse,
  type ClosingBriefResponse,
  type ClosingOpinionResponse,
  type InvoiceResponse,
  type PersistedFindingResponse,
  type ReadinessResponse,
} from "@ev-chargeops/api-client";

import type { ResponsibleConsumption } from "@/components/dashboard/dashboard-summary";
import {
  buildClosingProblems,
  formatClock,
  formatDay,
  formatEnergy,
  plainSentence,
  type ClosingProblem,
  type ProblemSession,
} from "@/lib/billing/closing-problems";
import { useResidentContext } from "@/lib/billing/resident-context";
import { findingTitle, nextStepLabel } from "@/lib/vocabulary";

const apiUrl = process.env.NEXT_PUBLIC_API_URL ?? "/api";

function formatCents(cents: number): string {
  const dollars = Math.trunc(Math.abs(cents) / 100);
  const rest = Math.abs(cents) % 100;
  return `${cents < 0 ? "-" : ""}$${dollars.toLocaleString("en-US")}.${String(rest).padStart(2, "0")}`;
}

function formatKwh(value: string): string {
  return `${Number(value).toLocaleString("en-US", {
    minimumFractionDigits: 3,
    maximumFractionDigits: 3,
  })} kWh`;
}

/** `2026-05` as a person says it: May 2026. */
function monthLabel(periodValue: string): string {
  const [year, month] = periodValue.split("-").map(Number);
  return new Intl.DateTimeFormat("en-US", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(Date.UTC(year, month - 1, 1)));
}

const LOADING = { status: "loading" } as const;

type CloseState =
  | { status: "loading" }
  | { status: "not_opened" }
  | { status: "error"; message: string }
  | {
      status: "ready";
      period: BillingPeriodResponse;
      readiness: ReadinessResponse;
      invoices: InvoiceResponse[];
      findings: PersistedFindingResponse[];
    };

/** The month's closing, in the order a manager decides it.
 *
 * Can I close, what is in the way, what will be billed. The verdict and the
 * approval sit at the top; below them is a short list of problems, each with
 * its action beside it; the full opinion and its evidence are one click away
 * and never in the way. The approval stays disabled until the blockers are
 * gone and the analysis has been run in this visit: it is a judgement on
 * evidence the manager saw, not a button that happens to be there.
 */
export function PeriodClose({
  accessToken,
  periodValue,
  sessions,
  consumption,
}: {
  accessToken: string;
  periodValue: string;
  sessions: ProblemSession[];
  consumption: ResponsibleConsumption[];
}) {
  const router = useRouter();
  const { context, enter } = useResidentContext();
  const residentContextId = context?.id ?? null;
  // An opinion is a statement about one period; carrying it across a period
  // change would attribute one month's findings to another.
  const [opinionFor, setOpinionFor] = useState<{
    periodValue: string;
    opinion: ClosingOpinionResponse;
  } | null>(null);
  // A brief explains the findings as they stood when it was written. It is
  // keyed to the load it was written against, so recording a decision or
  // reloading the period drops it instead of leaving stale advice on screen.
  const [briefFor, setBriefFor] = useState<{
    key: string;
    brief: ClosingBriefResponse;
  } | null>(null);
  const [busy, setBusy] = useState<
    "opinion" | "brief" | "close" | "decision" | "open" | null
  >(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Said where the summary would have appeared, not at the top of the page.
  const [briefNotice, setBriefNotice] = useState<string | null>(null);
  const sessionsById = useMemo(
    () => new Map(sessions.map((item) => [item.id, item])),
    [sessions],
  );
  const [generation, setGeneration] = useState(0);
  // Tagging the result with the request it answers lets a reload fall back to
  // loading without the effect writing state synchronously on its way in.
  const requestKey = `${periodValue}:${generation}`;
  const [resolved, setResolved] = useState<{
    key: string;
    state: CloseState;
  } | null>(null);
  const state: CloseState =
    resolved?.key === requestKey ? resolved.state : LOADING;

  useEffect(() => {
    // Nothing here is readable under a resident context; asking anyway would
    // only produce refusals for the audit log.
    if (residentContextId != null) return;
    let ignore = false;

    async function load(): Promise<CloseState> {
      const known = await listBillingPeriods(accessToken, { baseUrl: apiUrl });
      const period = known.items.find(
        (item) => item.periodValue === periodValue,
      );
      // Looking at a month must not create one. Opening a period is a decision
      // the manager takes explicitly, not a side effect of loading a page.
      if (period === undefined) {
        return { status: "not_opened" };
      }
      const [readiness, invoices, findings] = await Promise.all([
        getBillingPeriodReadiness(period.id, accessToken, { baseUrl: apiUrl }),
        listInvoices(accessToken, { periodId: period.id }, { baseUrl: apiUrl }),
        listFindings(period.id, accessToken, { baseUrl: apiUrl }),
      ]);
      return {
        status: "ready",
        period: readiness.period,
        readiness: readiness.readiness,
        invoices: invoices.items,
        findings: findings.items,
      };
    }

    void load()
      .then(async (loaded) => {
        if (ignore) return;
        setResolved({ key: requestKey, state: loaded });
        if (loaded.status !== "ready" || loaded.period.status === "closed") {
          return;
        }
        // A summary already written for these exact findings is shown again
        // without asking the model. Having none is the ordinary case.
        const stored = await readClosingBrief(loaded.period.id, accessToken, {
          baseUrl: apiUrl,
        }).catch(() => null);
        if (!ignore && stored) setBriefFor({ key: requestKey, brief: stored });
      })
      .catch(() => {
        if (!ignore) {
          setResolved({
            key: requestKey,
            state: {
              status: "error",
              message: "Could not load the closing for this period.",
            },
          });
        }
      });

    return () => {
      ignore = true;
    };
  }, [accessToken, periodValue, generation, requestKey, residentContextId]);

  const writeBrief = useCallback(
    async (periodId: string, key: string) => {
      setBusy("brief");
      setBriefNotice(null);
      try {
        const result = await writeClosingBrief(periodId, accessToken, {
          baseUrl: apiUrl,
        });
        setBriefFor({ key, brief: result.brief });
      } catch (error: unknown) {
        // Every refusal leaves the analysis on screen untouched, so the
        // message only has to say why there is no summary.
        const status = error instanceof ApiError ? error.status : null;
        setBriefNotice(
          status === 503
            ? null
            : status === 409
              ? "The month changed since the analysis. Run it again."
              : "The explanations could not be written this time. Everything below is unaffected.",
        );
      } finally {
        setBusy(null);
      }
    },
    [accessToken],
  );

  const runOpinion = useCallback(async () => {
    if (state.status !== "ready") return;
    setBusy("opinion");
    setNotice(null);
    setBriefNotice(null);
    const periodId = state.period.id;
    try {
      const result = await generateClosingOpinion(periodId, accessToken, {
        baseUrl: apiUrl,
      });
      setOpinionFor({ periodValue, opinion: result.opinion });
      const next = generation + 1;
      setGeneration(next);
      // The summary follows the analysis without a second click. If it fails
      // the screen already says everything, in the rules' own words.
      await writeBrief(periodId, `${periodValue}:${next}`);
    } catch {
      setNotice("Could not analyse the month.");
      setBusy(null);
    }
  }, [state, accessToken, periodValue, generation, writeBrief]);

  const runBrief = useCallback(async () => {
    if (state.status !== "ready") return;
    await writeBrief(state.period.id, requestKey);
  }, [state, writeBrief, requestKey]);

  const runClose = useCallback(async () => {
    if (state.status !== "ready") return;
    setBusy("close");
    setNotice(null);
    try {
      await closeBillingPeriod(state.period.id, accessToken, {
        baseUrl: apiUrl,
      });
      setGeneration((value) => value + 1);
    } catch (error: unknown) {
      // A 409 is the period defending itself: something changed between the
      // readiness read and the approval, so the screen reloads instead of
      // insisting.
      setNotice(
        error instanceof ApiError && error.status === 409
          ? "The period changed since it was last read and was not closed. Review the blockers."
          : "Could not close the period.",
      );
      setGeneration((value) => value + 1);
    } finally {
      setBusy(null);
    }
  }, [state, accessToken]);

  const openPeriod = useCallback(async () => {
    setBusy("open");
    setNotice(null);
    try {
      await openBillingPeriod({ periodValue }, accessToken, {
        baseUrl: apiUrl,
      });
      setGeneration((value) => value + 1);
    } catch {
      setNotice("Could not open the period.");
    } finally {
      setBusy(null);
    }
  }, [accessToken, periodValue]);

  const decide = useCallback(
    async (findingIds: string[], note: string) => {
      if (state.status !== "ready") return;
      setBusy("decision");
      setNotice(null);
      try {
        // One reason, recorded on every finding of the problem. The server
        // keeps a decision per finding, so the history stays as granular as
        // the analysis even though the manager wrote the reason once.
        for (const findingId of findingIds) {
          await decideFinding(state.period.id, findingId, note, accessToken, {
            baseUrl: apiUrl,
          });
        }
      } catch {
        setNotice("Could not record the decision. Some findings may still be open.");
      } finally {
        setGeneration((value) => value + 1);
        setBusy(null);
      }
    },
    [state, accessToken],
  );

  const impersonate = useCallback(
    async (invoice: InvoiceResponse) => {
      await enter(invoice.unitId);
      router.push(`/invoices/${invoice.id}?from=closing`);
    },
    [enter, router],
  );

  // Under a resident context the scope is narrowed to one unit and to reading,
  // so the close endpoints correctly reject it. Saying so beats reporting the
  // refusal as a failure to load.
  if (context != null) {
    return (
      <p className="invoice-status">
        The closing is not visible in the resident view. Leave the view of unit{" "}
        {context.unitCode} to resume operations.
      </p>
    );
  }

  if (state.status === "loading" && resolved === null) {
    return <p className="invoice-status">Loading closing…</p>;
  }
  // While a reload is in flight the previous answer stays on screen, so
  // recording a decision does not blank the page the manager is working on.
  const shown: CloseState =
    state.status === "loading" && resolved !== null ? resolved.state : state;
  if (shown.status === "loading") {
    return <p className="invoice-status">Loading closing…</p>;
  }
  if (shown.status === "error") {
    return <p className="invoice-status error">{shown.message}</p>;
  }
  if (shown.status === "not_opened") {
    return (
      <section className="period-close" aria-labelledby="period-close-title">
        <div className="dashboard-section-heading">
          <h2 id="period-close-title">{monthLabel(periodValue)}</h2>
          <span>Not opened yet</span>
        </div>
        {notice ? <p className="invoice-status error">{notice}</p> : null}
        <p className="invoice-note">
          Opening the month is the first step of the closing. Nothing is
          charged now.
        </p>
        <button
          type="button"
          className="primary-dashboard-action compact"
          onClick={() => void openPeriod()}
          disabled={busy != null}
        >
          {busy === "open"
            ? "Opening…"
            : `Open the closing for ${monthLabel(periodValue)}`}
        </button>
        <ConsumptionByUnit consumption={consumption} />
      </section>
    );
  }

  const { period, readiness, invoices, findings } = shown;
  const closed = period.status === "closed";
  const opinion =
    opinionFor?.periodValue === periodValue ? opinionFor.opinion : null;
  // The stored analysis outlives this screen; coming back to the month must
  // show its problems without asking for it to be run again.
  const analysed =
    opinion != null ||
    !readiness.blockers.some((item) => item.code === "NO_CLOSING_OPINION");
  const brief = briefFor?.key === requestKey ? briefFor.brief : null;
  const problems = buildClosingProblems(
    findings,
    readiness,
    sessionsById,
    period.timezone,
  );
  const toResolve = problems.filter((item) => item.blocking);
  const settled = problems.filter((item) => item.settled);
  const canClose = readiness.canClose && opinion != null;
  const record = findings.filter((item) => item.severity !== "info");
  const notes = findings.filter((item) => item.severity === "info");

  const verdict = closed
    ? "Closed"
    : !analysed
      ? "Not analysed yet"
      : toResolve.length > 0
        ? "Cannot be closed yet"
        : "Ready to close";
  const sentence = closed
    ? `Approved by ${period.approvedByName ?? "the manager"}. ${invoices.length} invoices were issued.`
    : !analysed
      ? "Run the analysis to see whether this month can be closed and what, if anything, is in the way."
      : plainSentence(problems);

  return (
    <>
      <section className="period-close closing-verdict" aria-labelledby="period-close-title">
        <div className="closing-verdict-top">
          <div>
            <p className="closing-verdict-month">{monthLabel(period.periodValue)}</p>
            <h2 id="period-close-title">{verdict}</h2>
          </div>
          {!closed && analysed ? (
            <span
              className={
                toResolve.length > 0 ? "closing-pill warn" : "closing-pill ok"
              }
            >
              {toResolve.length > 0
                ? `${toResolve.length} to resolve`
                : "Nothing to resolve"}
            </span>
          ) : null}
        </div>

        <p className="closing-verdict-sentence" aria-live="polite">
          {busy === "opinion" ? "Analysing the month…" : sentence}
        </p>
        {!closed && analysed ? (
          <p className="closing-verdict-source">
            {busy === "brief" ? (
              "Writing the explanations…"
            ) : brief ? (
              <>
                The explanations below were written by an AI model from this
                analysis and checked against it. It decides nothing.
              </>
            ) : (
              <>
                {briefNotice ? `${briefNotice} ` : null}
                <button
                  type="button"
                  className="closing-link"
                  onClick={() => void runBrief()}
                  disabled={busy != null}
                >
                  Explain each problem in plain language
                </button>
              </>
            )}
          </p>
        ) : null}

        {notice ? <p className="invoice-status error">{notice}</p> : null}

        {!closed ? (
          <div className="closing-verdict-actions">
            {analysed && problems.length > 0 ? (
              <div
                className="closing-progress"
                role="img"
                aria-label={`${settled.length} of ${toResolve.length + settled.length} resolved`}
              >
                <div>
                  <span
                    style={{
                      width: `${
                        toResolve.length + settled.length === 0
                          ? 100
                          : Math.round(
                              (settled.length /
                                (toResolve.length + settled.length)) *
                                100,
                            )
                      }%`,
                    }}
                  />
                </div>
                <p>
                  {settled.length} of {toResolve.length + settled.length}{" "}
                  resolved
                </p>
              </div>
            ) : (
              <span />
            )}
            <div className="closing-buttons">
              <button
                type="button"
                className={
                  analysed
                    ? "closing-secondary"
                    : "primary-dashboard-action compact"
                }
                onClick={() => void runOpinion()}
                disabled={busy != null}
              >
                {busy === "opinion"
                  ? "Analysing…"
                  : analysed
                    ? "Run the analysis again"
                    : "Analyse the month"}
              </button>
              {analysed ? (
                <button
                  type="button"
                  className="primary-dashboard-action compact"
                  onClick={() => void runClose()}
                  disabled={!canClose || busy != null}
                >
                  {busy === "close" ? "Closing…" : "Approve and issue invoices"}
                </button>
              ) : null}
            </div>
          </div>
        ) : null}
        {!closed && analysed && !canClose ? (
          <p className="closing-verdict-hint">
            {readiness.canClose
              ? "Run the analysis again to approve: the approval records the analysis you saw in this visit."
              : "The approval unlocks when everything below is resolved."}
          </p>
        ) : null}
      </section>

      {!closed && problems.length > 0 ? (
        <section className="period-close" aria-labelledby="closing-problems-title">
          <div className="dashboard-section-heading">
            <h2 id="closing-problems-title">
              {toResolve.length > 0 ? "To resolve before closing" : "Reviewed"}
            </h2>
            <span>{record.length} findings, grouped</span>
          </div>
          <ul className="closing-problems">
            {problems.map((problem) => (
              <ProblemRow
                key={problem.key}
                problem={problem}
                issue={issueFor(problem, brief)}
                periodValue={period.periodValue}
                timeZone={period.timezone}
                disabled={busy != null}
                saving={busy === "decision"}
                onDecide={(ids, note) => void decide(ids, note)}
              />
            ))}
          </ul>
          {brief && brief.notAssessed.length > 0 ? (
            <p className="invoice-note">
              Not assessed: {brief.notAssessed.join(" ")}
            </p>
          ) : null}
        </section>
      ) : null}

      <section className="period-close" aria-labelledby="closing-billed-title">
        <div className="dashboard-section-heading">
          <h2 id="closing-billed-title">
            {closed ? "What was billed" : "What will be billed"}
          </h2>
          <span>{readiness.sessionCount} sessions in the month</span>
        </div>
        <BilledSummary
          readiness={readiness}
          invoices={invoices}
          closed={closed}
          mismatch={findings.some((item) => item.code === "AGGREGATE_MISMATCH")}
        />
        {closed ? null : <ConsumptionByUnit consumption={consumption} />}

        {invoices.length > 0 ? (
          <div className="issued-invoices">
            <div className="responsible-table-frame">
              <table aria-label="Invoices issued">
                <thead>
                  <tr>
                    <th>Unit</th>
                    <th>Responsible</th>
                    <th>Energy</th>
                    <th>Total</th>
                    <th>Invoice</th>
                  </tr>
                </thead>
                <tbody>
                  {invoices.map((invoice) => (
                    <tr key={invoice.id}>
                      <td>{invoice.unitCode}</td>
                      <td>{invoice.contactLabel}</td>
                      <td>{formatKwh(invoice.energyKwh)}</td>
                      <td>{formatCents(invoice.totalCents)}</td>
                      <td className="invoice-row-actions">
                        <Link href={`/invoices/${invoice.id}?from=closing`}>
                          Open
                        </Link>
                        <button
                          type="button"
                          onClick={() => void impersonate(invoice)}
                        >
                          View as resident
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}
      </section>

      {findings.length > 0 ? (
        <details className="closing-details closing-record">
          <summary>
            Full closing opinion and evidence ({record.length}{" "}
            {record.length === 1 ? "finding" : "findings"})
          </summary>
          <p className="invoice-note">
            This is the record: every finding the rules produced, with the data
            behind it and any decision taken. Nothing above replaces it.
          </p>
          {/* A check that passed, or one that could not run, is a statement
              about the month, not something to resolve. It is said once, as
              prose, and never listed among the findings. */}
          {notes.map((finding) => (
            <div key={finding.id} className="closing-record-check">
              <p>
                <strong>{findingTitle(finding.code)}.</strong>{" "}
                {finding.explanation}
              </p>
              <Evidence finding={finding} timeZone={period.timezone} />
            </div>
          ))}
          <ul className="closing-record-list">
            {record.map((finding) => (
              <li key={finding.id}>
                <strong>{findingTitle(finding.code)}</strong>
                <span className="closing-record-meta">
                  {finding.severity === "critical" ? "Blocks" : "Does not block"}
                  {finding.resolvedAt
                    ? ` · decided by ${finding.resolvedByName ?? "the manager"}`
                    : ""}
                </span>
                <p>{finding.explanation}</p>
                <Evidence finding={finding} timeZone={period.timezone} />
                {finding.resolutionNote ? (
                  <p className="closing-record-note">
                    Decision: {finding.resolutionNote}
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </>
  );
}

/** The model's wording for a problem, when it wrote about exactly that one.
 *
 * The list is built by rules; the summary only lends it sentences. A row takes
 * an issue's text when the issue is about the same findings: the same session,
 * or, for problems with no session, the same kind of finding.
 */
/** What a row borrows from the summary. A null part keeps the rules' text. */
type RowWording = {
  explanation: string | null;
  nextStep: string;
  nextStepDetail: string | null;
};

function issueFor(
  problem: ClosingProblem,
  brief: ClosingBriefResponse | null,
): RowWording | null {
  if (!brief) return null;
  const codes = new Set(problem.findings.map((item) => item.code));
  if (problem.kind === "unassigned") codes.add("UNASSIGNED_ENERGY");
  const matches = brief.issues.filter((issue) => {
    if (!issue.findingCodes.some((code) => codes.has(code))) return false;
    if (problem.kind === "unassigned" || problem.kind === "reconciliation") {
      return true;
    }
    return issue.sessionIds.some((id) => problem.sessionIds.includes(id));
  });
  if (matches.length === 0) return null;
  if (matches.length === 1) {
    return {
      explanation: matches[0].explanation,
      nextStep: matches[0].nextStep,
      nextStepDetail: matches[0].nextStepDetail,
    };
  }
  // Several issues for one row means the model split it differently, one per
  // night where the row groups the nights. No single text of the model speaks
  // for the row, so the row keeps the rules' wording. The step is kept only
  // when every issue names the same one, without its detail, which is about
  // one night, and only when it says more than the row's own button does.
  const steps = new Set(matches.map((issue) => issue.nextStep));
  if (steps.size !== 1) return null;
  const step = matches[0].nextStep;
  const sameAsButton =
    (step === "record_decision" && problem.action === "decide") ||
    (step === "assign_unit" && problem.action === "assign");
  if (sameAsButton || step === "no_action") return null;
  return { explanation: null, nextStep: step, nextStepDetail: null };
}

function ProblemRow({
  problem,
  issue,
  periodValue,
  timeZone,
  disabled,
  saving,
  onDecide,
}: {
  problem: ClosingProblem;
  issue: RowWording | null;
  periodValue: string;
  timeZone: string;
  disabled: boolean;
  saving: boolean;
  onDecide: (findingIds: string[], note: string) => void;
}) {
  const [deciding, setDeciding] = useState<{
    label: string;
    findingIds: string[];
  } | null>(null);
  const [note, setNote] = useState("");
  const state = problem.settled ? "settled" : problem.blocking ? "blocking" : "review";

  return (
    <li className={`closing-problem ${state}`}>
      <div className="closing-problem-main">
        <div className="closing-problem-text">
          <span className="closing-problem-tag">
            {problem.settled
              ? "Decided"
              : problem.blocking
                ? "Blocks the closing"
                : "Worth a look · does not block"}
          </span>
          <h3>{problem.title}</h3>
          <p>{issue?.explanation ?? problem.summary}</p>
          {issue && !problem.settled ? (
            <p className="closing-problem-step">
              <strong>{nextStepLabel(issue.nextStep)}.</strong>
              {issue.nextStepDetail ? ` ${issue.nextStepDetail}` : null}
            </p>
          ) : null}
          {problem.decisionNote ? (
            <p className="closing-problem-step">Decision: {problem.decisionNote}</p>
          ) : null}
        </div>
        <div className="closing-problem-action">
          {problem.settled ? null : problem.action === "assign" ? (
            <Link
              className="closing-secondary"
              href={`/sessions?status=pending_review&period=${periodValue}`}
            >
              Assign units
            </Link>
          ) : problem.action === "decide" && problem.openFindingIds.length > 0 ? (
            <button
              type="button"
              className="closing-secondary"
              disabled={disabled}
              onClick={() =>
                setDeciding(
                  deciding
                    ? null
                    : {
                        label:
                          problem.parts.length > 1
                            ? `all ${problem.parts.length} nights`
                            : "this problem",
                        findingIds: problem.openFindingIds,
                      },
                )
              }
            >
              Record decision
            </button>
          ) : null}
        </div>
      </div>

      {deciding ? (
        <form
          className="closing-decision"
          onSubmit={(event) => {
            event.preventDefault();
            onDecide(deciding.findingIds, note.trim());
            setDeciding(null);
            setNote("");
          }}
        >
          <label htmlFor={`note-${problem.key}`}>
            Why can this be billed as it is? Your reason is kept in the
            history, for {deciding.label}.
          </label>
          <div>
            <input
              id={`note-${problem.key}`}
              value={note}
              onChange={(event) => setNote(event.target.value)}
              placeholder="Vendor confirmed a clock fault; energy matches the building meter"
              minLength={3}
              required
              autoFocus
            />
            <button
              type="submit"
              className="primary-dashboard-action compact"
              disabled={disabled || note.trim().length < 3}
            >
              {saving ? "Saving…" : "Save decision"}
            </button>
            <button
              type="button"
              className="closing-link"
              onClick={() => setDeciding(null)}
            >
              Cancel
            </button>
          </div>
        </form>
      ) : null}

      {problem.parts.length > 1 ? (
        <details className="closing-details">
          <summary>Show the {problem.parts.length} nights</summary>
          <ul className="closing-parts">
            {problem.parts.map((part) => (
              <li key={part.key}>
                <div>
                  <strong>{part.label}</strong>
                  <span>{part.detail}</span>
                </div>
                {part.settled ? (
                  <span className="closing-problem-tag">Decided</span>
                ) : part.openFindingIds.length > 0 ? (
                  <button
                    type="button"
                    className="closing-link"
                    disabled={disabled}
                    onClick={() =>
                      setDeciding({
                        label: `the night of ${part.label} only`,
                        findingIds: part.openFindingIds,
                      })
                    }
                  >
                    Decide this night only
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      ) : problem.parts.length === 1 ? (
        <p className="closing-problem-step">{problem.parts[0].detail}</p>
      ) : null}

      {problem.kind !== "unassigned" &&
      problem.findings.length > 0 &&
      problem.parts.length <= 1 ? (
        <details className="closing-details">
          <summary>Show the data</summary>
          {problem.findings.map((finding) => (
            <Evidence key={finding.id} finding={finding} timeZone={timeZone} />
          ))}
        </details>
      ) : null}
    </li>
  );
}

const EVIDENCE_LABELS: Record<string, string> = {
  average_power_kw: "Average power",
  rated_power_kw: "Charger rating",
  energy_kwh: "Energy",
  duration_h: "Duration",
  previous_start: "Other session started",
  previous_end: "Other session ended",
  overlapping_start: "This session started",
  unit_median_kwh: "Unit's usual session",
  sessions: "Sessions",
  sessions_energy_kwh: "Sum of sessions",
  charger_aggregate_kwh: "Charger total",
  difference_kwh: "Difference",
  tolerance_kwh: "Allowed difference",
  started_at: "Started",
  ended_at: "Ended",
};

const ISO_INSTANT = /^\d{4}-\d{2}-\d{2}T/;

/** A finding's evidence, with the engine's field names turned into words. */
function Evidence({
  finding,
  timeZone,
}: {
  finding: PersistedFindingResponse;
  timeZone: string;
}) {
  const rows = Object.entries(finding.evidence).filter(
    ([key]) => key in EVIDENCE_LABELS,
  );
  if (rows.length === 0) return null;
  return (
    <dl className="closing-evidence">
      {rows.map(([key, value]) => (
        <div key={key}>
          <dt>{EVIDENCE_LABELS[key]}</dt>
          <dd>
            {ISO_INSTANT.test(value)
              ? `${formatDay(value, timeZone)}, ${formatClock(value, timeZone)}`
              : key.endsWith("_kwh")
                ? formatEnergy(value)
                : key.endsWith("_kw")
                  ? `${Number(value)} kW`
                  : key === "duration_h"
                    ? `${Math.round(Number(value) * 60)} min`
                    : value}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * Who used the charger in the month, before any price is applied. It is shown
 * from the first visit, before the month is opened, because it is what the
 * manager is about to open a closing for.
 */
function ConsumptionByUnit({
  consumption,
}: {
  consumption: ResponsibleConsumption[];
}) {
  if (consumption.length === 0) return null;
  return (
    <details className="closing-details">
      <summary>Consumption by unit</summary>
      <div className="responsible-table-frame">
        <table aria-label="Consumption by responsible unit">
          <thead>
            <tr>
              <th>Unit</th>
              <th>Status</th>
              <th>Sessions</th>
              <th>Energy</th>
            </tr>
          </thead>
          <tbody>
            {consumption.map((responsible) => (
              <tr key={responsible.key}>
                <td>{responsible.label}</td>
                <td>
                  <span
                    className={responsible.assigned ? "assigned" : "pending"}
                  >
                    {responsible.assigned ? "Identified" : "Needs a unit"}
                  </span>
                </td>
                <td>{responsible.sessionCount}</td>
                <td>{formatEnergy(responsible.energyKwh)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

/** Three numbers: what gets billed, what has no owner, whether the meter agrees.
 *
 * The unassigned figure is also given in money, because the question a
 * building argues about is whether neighbours without an electric car pay for
 * the ones who have one.
 */
function BilledSummary({
  readiness,
  invoices,
  closed,
  mismatch,
}: {
  readiness: ReadinessResponse;
  invoices: InvoiceResponse[];
  closed: boolean;
  mismatch: boolean;
}) {
  const billed = invoices.reduce((total, invoice) => total + invoice.totalCents, 0);
  const unassignedKwh =
    Number(readiness.periodEnergyKwh) - Number(readiness.billableEnergyKwh);
  const external = readiness.externalDifferenceKwh;
  const internal = Number(readiness.internalDifferenceKwh);

  return (
    <>
      <dl className="closing-tiles">
        <div>
          <dt>{closed ? "Billed" : "Ready to bill"}</dt>
          <dd>
            {closed ? formatCents(billed) : formatEnergy(readiness.billableEnergyKwh)}
          </dd>
          <p>
            {closed
              ? `${formatEnergy(readiness.billableEnergyKwh)} on ${invoices.length} invoices`
              : `${readiness.billableCount} sessions with a responsible unit`}
          </p>
        </div>
        <div className={readiness.pendingCount > 0 ? "warn" : undefined}>
          <dt>Not assigned</dt>
          <dd>
            {readiness.pendingCount > 0 ? formatEnergy(unassignedKwh) : "Nothing"}
          </dd>
          <p>
            {readiness.pendingCount === 0
              ? "Every session has a responsible unit"
              : readiness.unassignedValueCents == null
                ? `${readiness.pendingCount} sessions; no tariff in effect to price them`
                : `${formatCents(readiness.unassignedValueCents)} that would be split among all residents`}
          </p>
        </div>
        <div className={mismatch ? "warn" : undefined}>
          <dt>Charger total</dt>
          <dd>
            {external == null ? "No reading" : mismatch ? "Does not match" : "Matches"}
          </dd>
          <p>
            {external == null
              ? "The charger's own total was not imported"
              : `${formatEnergy(Math.abs(Number(external)))} apart from the sum of sessions${mismatch ? "" : ", within tolerance"}`}
          </p>
        </div>
      </dl>
      {/* Unassigned energy already explains a gap of its own size. Only a
          difference beyond it is a separate problem worth a line. */}
      {Math.abs(Math.abs(internal) - unassignedKwh) > 0.0005 ? (
        <p className="invoice-status error">
          The invoices and the sessions differ by {formatEnergy(Math.abs(internal))}.
          This blocks the closing.
        </p>
      ) : null}
    </>
  );
}
