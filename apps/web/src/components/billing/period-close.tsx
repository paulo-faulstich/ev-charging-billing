"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import {
  ApiError,
  closeBillingPeriod,
  decideFinding,
  excludeSession,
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
  chargerCheck,
  formatClock,
  formatDay,
  formatEnergy,
  plainSentence,
  type ClosingProblem,
  type ExclusionGroup,
  type ProblemSession,
} from "@/lib/billing/closing-problems";
import { useResidentContext } from "@/lib/billing/resident-context";
import { findingTitle, nextStepLabel } from "@/lib/vocabulary";

import { AgentPlan } from "./agent-plan";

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
  onSessionsChanged,
}: {
  accessToken: string;
  periodValue: string;
  sessions: ProblemSession[];
  consumption: ResponsibleConsumption[];
  /** The session list above this screen is stale after an exclusion. */
  onSessionsChanged?: () => void;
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
    "opinion" | "brief" | "close" | "decision" | "exclusion" | "open" | null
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
              : "New explanations could not be written this time. Everything below is unaffected.",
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

  const exclude = useCallback(
    async (sessionId: string, reason: string) => {
      if (state.status !== "ready") return;
      setBusy("exclusion");
      setNotice(null);
      const periodId = state.period.id;
      try {
        await excludeSession(sessionId, reason, accessToken, apiUrl);
      } catch (error: unknown) {
        setNotice(
          error instanceof ApiError && error.status === 409
            ? "That session can no longer be excluded. The month may have changed."
            : "Could not exclude the session.",
        );
        setGeneration((value) => value + 1);
        setBusy(null);
        return;
      }
      try {
        // The findings were written about the month with this session in it.
        // The rules run again at once, so the list below is about the month
        // as it now is. Only the rules: no model is asked to write anything.
        const result = await generateClosingOpinion(periodId, accessToken, {
          baseUrl: apiUrl,
        });
        setOpinionFor({ periodValue, opinion: result.opinion });
      } catch {
        setNotice(
          "The session was excluded, but the analysis did not run again. Run it before approving.",
        );
      } finally {
        onSessionsChanged?.();
        setGeneration((value) => value + 1);
        setBusy(null);
      }
    },
    [state, accessToken, periodValue, onSessionsChanged],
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
  const flaggedIds = new Set(
    problems.filter((item) => !item.settled).flatMap((item) => item.sessionIds),
  );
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
        {busy === "opinion" || busy === "brief" ? (
          <ClosingLoader
            phase={busy}
            sessions={sessions}
            flaggedIds={flaggedIds}
            periodValue={period.periodValue}
            timeZone={period.timezone}
          />
        ) : !closed && analysed ? (
          <p className="closing-verdict-source">
            {brief ? (
              <>
                The explanations below were written by an AI model from this
                analysis and checked against it. It decides nothing.
                {briefNotice ? ` ${briefNotice}` : null}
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

      {!closed && analysed ? (
        <AgentPlan
          accessToken={accessToken}
          periodId={period.id}
          timeZone={period.timezone}
          canAsk={toResolve.length > 0}
          generation={generation}
          onChanged={() => {
            onSessionsChanged?.();
            setGeneration((value) => value + 1);
          }}
        />
      ) : null}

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
                readiness={readiness}
                disabled={busy != null}
                saving={busy === "decision"}
                excluding={busy === "exclusion"}
                onDecide={(ids, note) => void decide(ids, note)}
                onExclude={(id, reason) => void exclude(id, reason)}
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
  readiness,
  disabled,
  saving,
  excluding,
  onDecide,
  onExclude,
}: {
  problem: ClosingProblem;
  issue: RowWording | null;
  periodValue: string;
  timeZone: string;
  readiness: ReadinessResponse;
  disabled: boolean;
  saving: boolean;
  excluding: boolean;
  onDecide: (findingIds: string[], note: string) => void;
  onExclude: (sessionId: string, reason: string) => void;
}) {
  const [deciding, setDeciding] = useState<{
    label: string;
    findingIds: string[];
  } | null>(null);
  const [note, setNote] = useState("");
  const [excludingOpen, setExcludingOpen] = useState(false);
  const canExclude = !problem.settled && problem.exclusionGroups.length > 0;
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
              onClick={() => {
                setExcludingOpen(false);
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
                );
              }}
            >
              Record decision
            </button>
          ) : null}
          {canExclude ? (
            <button
              type="button"
              className="closing-secondary"
              disabled={disabled}
              onClick={() => {
                setDeciding(null);
                setExcludingOpen((open) => !open);
              }}
            >
              Exclude a session
            </button>
          ) : null}
        </div>
      </div>

      {excludingOpen && canExclude ? (
        <ExclusionForm
          problemKey={problem.key}
          groups={problem.exclusionGroups}
          readiness={readiness}
          timeZone={timeZone}
          disabled={disabled}
          saving={excluding}
          onCancel={() => setExcludingOpen(false)}
          onExclude={(id, reason) => {
            onExclude(id, reason);
            setExcludingOpen(false);
          }}
        />
      ) : null}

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

/** Leaving one session out of billing, with the evidence beside the choice.
 *
 * The overlap rule will not say which record is the duplicate, and this form
 * does not say it either. What it adds is the one independent measurement the
 * product has: the charger's own total, recomputed for the session picked.
 * Nothing is preselected, so the manager chooses with that line in view.
 */
function ExclusionForm({
  problemKey,
  groups,
  readiness,
  timeZone,
  disabled,
  saving,
  onCancel,
  onExclude,
}: {
  problemKey: string;
  groups: ExclusionGroup[];
  readiness: ReadinessResponse;
  timeZone: string;
  disabled: boolean;
  saving: boolean;
  onCancel: () => void;
  onExclude: (sessionId: string, reason: string) => void;
}) {
  const single = groups.length === 1 && groups[0].sessions.length === 1;
  const [selected, setSelected] = useState<string | null>(
    single ? groups[0].sessions[0].id : null,
  );
  const [reason, setReason] = useState("");
  const chosen = groups
    .flatMap((group) => group.sessions)
    .find((item) => item.id === selected);
  const check = chosen ? chargerCheck(chosen.energyKwh, readiness) : null;

  return (
    <form
      className="closing-decision closing-exclusion"
      onSubmit={(event) => {
        event.preventDefault();
        if (!selected) return;
        onExclude(selected, reason.trim());
      }}
    >
      <p className="closing-exclusion-lead">
        Excluding leaves a session out of the invoices. It stays on record with
        its finding, and you can restore it from Sessions until the month
        closes.
      </p>
      {single ? null : (
        <fieldset>
          <legend>Which session should not be billed?</legend>
          {groups.map((group) => (
            <div key={group.label} className="closing-exclusion-group">
              {groups.length > 1 ? <strong>{group.label}</strong> : null}
              {group.sessions.map((item) => (
                <label key={item.id}>
                  <input
                    type="radio"
                    name={`exclude-${problemKey}`}
                    value={item.id}
                    checked={selected === item.id}
                    onChange={() => setSelected(item.id)}
                    disabled={disabled}
                  />
                  <span>
                    {item.unitLabel ?? "No unit"} · {formatClock(item.startedAt, timeZone)}
                    {" to "}
                    {formatClock(item.endedAt, timeZone)} · {formatEnergy(item.energyKwh)}
                  </span>
                </label>
              ))}
            </div>
          ))}
        </fieldset>
      )}
      {check ? (
        <p className={`closing-exclusion-check ${check.verdict}`} role="status">
          {check.text}
        </p>
      ) : null}
      <label htmlFor={`exclusion-reason-${problemKey}`}>
        Why should this session not be billed? Your reason is kept in the
        history.
      </label>
      <div>
        <input
          id={`exclusion-reason-${problemKey}`}
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          placeholder="Same charge imported twice; vendor confirmed one session"
          minLength={3}
          required
        />
        <button
          type="submit"
          className="primary-dashboard-action compact"
          disabled={disabled || !selected || reason.trim().length < 3}
        >
          {saving ? "Excluding…" : "Exclude from billing"}
        </button>
        <button type="button" className="closing-link" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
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
 * What the manager watches while the month is analysed and explained.
 *
 * The wait is long, up to half a minute, because a model writes the
 * explanations. Instead of a spinner the loader replays the month that is
 * being read: one bar per day, as tall as the energy charged that day, with a
 * cursor walking the days and naming what it finds. Days that hold a problem
 * are marked. Nothing here is progress, and it does not pretend to be: the
 * request is a single call, so the only honest measure shown is the time.
 */
function ClosingLoader({
  phase,
  sessions,
  flaggedIds,
  periodValue,
  timeZone,
}: {
  phase: "opinion" | "brief";
  sessions: ProblemSession[];
  flaggedIds: Set<string>;
  periodValue: string;
  timeZone: string;
}) {
  const days = useMemo(
    () => monthDays(sessions, flaggedIds, periodValue, timeZone),
    [sessions, flaggedIds, periodValue, timeZone],
  );
  const [cursor, setCursor] = useState(0);
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const walk = still
      ? null
      : window.setInterval(
          () => setCursor((value) => (value + 1) % Math.max(days.length, 1)),
          230,
        );
    const clock = window.setInterval(() => setSeconds((value) => value + 1), 1000);
    return () => {
      if (walk != null) window.clearInterval(walk);
      window.clearInterval(clock);
    };
  }, [days.length]);

  const peak = Math.max(...days.map((day) => day.energyKwh), 1);
  const day = days[cursor] ?? null;
  return (
    <div className="closing-loader" role="status" aria-live="off">
      <div className="closing-loader-bars" aria-hidden="true">
        {days.map((item, index) => {
          const behind = (cursor - index + days.length) % days.length;
          return (
            <span
              key={item.label}
              className={[
                "closing-loader-bar",
                item.flagged ? "flagged" : "",
                behind === 0 ? "on" : behind < 5 ? "trail" : "",
              ].join(" ")}
              style={{ height: `${Math.max((item.energyKwh / peak) * 100, 4)}%` }}
            />
          );
        })}
      </div>
      <p className="closing-loader-day" aria-hidden="true">
        {day == null ? null : (
          <>
            <strong>{day.label}</strong>
            {day.sessionCount === 0
              ? " · no charging"
              : ` · ${day.sessionCount} ${day.sessionCount === 1 ? "session" : "sessions"} · ${formatEnergy(day.energyKwh)}`}
            {day.flagged ? <em> · part of a problem below</em> : null}
          </>
        )}
      </p>
      <p className="closing-verdict-source">
        {phase === "opinion"
          ? "Running the rules on every session of the month."
          : "A model is writing the explanations from these sessions. Every number it writes is then checked against the data."}{" "}
        <span className="closing-loader-clock">
          {seconds} s{phase === "brief" ? " · usually 20 to 40 s" : ""}
        </span>
      </p>
    </div>
  );
}

type LoaderDay = {
  label: string;
  sessionCount: number;
  energyKwh: number;
  flagged: boolean;
};

/** One entry per calendar day of the month, on the building's clock. */
function monthDays(
  sessions: ProblemSession[],
  flaggedIds: Set<string>,
  periodValue: string,
  timeZone: string,
): LoaderDay[] {
  const [year, month] = periodValue.split("-").map(Number);
  const count = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const name = new Intl.DateTimeFormat("en-US", {
    month: "short",
    timeZone: "UTC",
  }).format(new Date(Date.UTC(year, month - 1, 1)));
  const days: LoaderDay[] = Array.from({ length: count }, (_, index) => ({
    label: `${name} ${index + 1}`,
    sessionCount: 0,
    energyKwh: 0,
    flagged: false,
  }));
  const localDay = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
  for (const session of sessions) {
    const local = localDay.format(new Date(session.startedAt));
    if (!local.startsWith(periodValue)) continue;
    const day = days[Number(local.slice(8)) - 1];
    if (day === undefined) continue;
    day.sessionCount += 1;
    day.energyKwh += Number(session.energyKwh);
    if (flaggedIds.has(session.id)) day.flagged = true;
  }
  return days;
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
      {readiness.discardedCount > 0 ? (
        <p className="invoice-note">
          {readiness.discardedCount === 1
            ? "1 session"
            : `${readiness.discardedCount} sessions`}{" "}
          ({formatEnergy(readiness.discardedEnergyKwh)}) excluded from billing.
          {closed
            ? " They stay on record and were not invoiced."
            : " They stay on record and can be restored from Sessions until the month closes."}
        </p>
      ) : null}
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
