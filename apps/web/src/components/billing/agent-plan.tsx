"use client";

import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  approveAgentProposal,
  readLatestAgentRun,
  rejectAgentProposal,
  startAgentRun,
  type AgentProposalResponse,
  type AgentRunResponse,
  type AgentSessionResponse,
} from "@ev-chargeops/api-client";

import { formatClock, formatDay, formatEnergy } from "@/lib/billing/closing-problems";

const apiUrl = process.env.NEXT_PUBLIC_API_URL ?? "/api";

/** What the manager reads first on each entry: what approving it would do. */
function headline(proposal: AgentProposalResponse): string {
  if (proposal.kind === "hand_back") {
    if (proposal.reason === "check_with_vendor") return "Check with the charger vendor";
    if (proposal.reason === "reimport_export") return "Import the charger's file again";
    return "A question for you";
  }
  if (proposal.action === "assign_unit") {
    return `Bill this session to ${proposal.unitCode ?? "a unit"}`;
  }
  if (proposal.action === "exclude_session") return "Leave a session out of billing";
  return "Bill it as measured, with your decision";
}

function sessionLine(session: AgentSessionResponse | null | undefined, timeZone: string): string {
  if (!session) return "";
  const parts = [
    `${formatDay(session.startedAt, timeZone)}, ${formatClock(session.startedAt, timeZone)} to ${formatClock(session.endedAt, timeZone)}`,
    formatEnergy(session.energyKwh),
    session.unitCode ? `Unit ${session.unitCode}` : "no unit",
  ];
  if (session.cardId) parts.push(`card ${session.cardId}`);
  return parts.join(" · ");
}

function statusTag(proposal: AgentProposalResponse): string {
  switch (proposal.status) {
    case "approved":
      return `Approved${proposal.decidedByName ? ` by ${proposal.decidedByName}` : ""}`;
    case "rejected":
      return "Rejected";
    case "stale":
      return "Out of date";
    case "question":
      return proposal.reason === "ask_manager" ? "Needs your answer" : "Needs a check";
    default:
      return "Waiting for your decision";
  }
}

function errorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return "The agent could not be reached.";
  const code = (error.body as { error?: { code?: string } } | null)?.error?.code;
  switch (code) {
    case "AGENT_NOT_CONFIGURED":
      return "The agent is not enabled here: no model key is configured.";
    case "OPINION_STALE":
    case "OPINION_REQUIRED":
      return "Run the analysis again first, so the agent reads the month as it is.";
    case "PROPOSAL_STALE":
      return "The month changed since the agent looked at it. Ask it again.";
    case "NOTE_REQUIRED":
      return "Write your reason before accepting this finding.";
    default:
      return "That did not go through. Nothing was changed.";
  }
}

/** The agent's plan for the month: what it found, what it proposes, what it asks.
 *
 * Every proposal is approved or rejected on its own; there is no "approve all".
 * Accepting a finding asks for the manager's reason, because the decision is
 * theirs. The agent's explanation is the evidence they read before writing it.
 */
export function AgentPlan({
  accessToken,
  periodId,
  timeZone,
  canAsk,
  generation,
  onChanged,
}: {
  accessToken: string;
  periodId: string;
  timeZone: string;
  canAsk: boolean;
  generation: number;
  onChanged: () => void;
}) {
  const [run, setRun] = useState<AgentRunResponse | null>(null);
  const [busy, setBusy] = useState<"run" | string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    let ignore = false;
    void readLatestAgentRun(periodId, accessToken, { baseUrl: apiUrl })
      .then((latest) => {
        if (!ignore) setRun(latest);
      })
      .catch(() => {
        if (!ignore) setRun(null);
      });
    return () => {
      ignore = true;
    };
  }, [accessToken, periodId, generation]);

  const ask = useCallback(async () => {
    setBusy("run");
    setNotice(null);
    try {
      setRun(await startAgentRun(periodId, accessToken, { baseUrl: apiUrl }));
    } catch (error: unknown) {
      setNotice(errorMessage(error));
    } finally {
      setBusy(null);
    }
  }, [accessToken, periodId]);

  const decide = useCallback(
    async (proposal: AgentProposalResponse, approve: boolean, note: string | null) => {
      setBusy(proposal.id);
      setNotice(null);
      try {
        const next = approve
          ? await approveAgentProposal(proposal.id, note, accessToken, { baseUrl: apiUrl })
          : await rejectAgentProposal(proposal.id, note, accessToken, { baseUrl: apiUrl });
        setRun(next);
        if (approve) onChanged();
      } catch (error: unknown) {
        setNotice(errorMessage(error));
        onChanged();
      } finally {
        setBusy(null);
      }
    },
    [accessToken, onChanged],
  );

  const open = run?.proposals.filter((item) => item.status === "pending").length ?? 0;

  return (
    <section className="period-close agent-plan" aria-labelledby="agent-plan-title">
      <div className="dashboard-section-heading">
        <h2 id="agent-plan-title">Investigate with the agent</h2>
        {run ? <span>{open > 0 ? `${open} waiting for you` : "Nothing waiting"}</span> : null}
      </div>
      <p className="invoice-note">
        The agent reads the sessions, the cards and the charger&apos;s own total, and proposes
        how to resolve each item listed below. Nothing changes until you approve it, one at a time.
      </p>

      {canAsk ? (
        <button
          type="button"
          className={run ? "closing-secondary" : "primary-dashboard-action compact"}
          disabled={busy !== null}
          onClick={() => void ask()}
        >
          {busy === "run"
            ? "The agent is reading the month…"
            : run
              ? "Ask the agent again"
              : "Ask the agent to investigate"}
        </button>
      ) : null}

      {busy === "run" ? (
        <p className="invoice-note" role="status">
          It looks up sessions, cards and earlier months, then tests its plan against the rules.
          This usually takes under a minute.
        </p>
      ) : null}
      {notice ? <p className="invoice-status error">{notice}</p> : null}

      {run && !run.hasPlan ? (
        <p className="invoice-status error">
          The agent did not produce a plan this time. The items below are unaffected.
        </p>
      ) : null}
      {run?.stale ? (
        <p className="invoice-status error">
          The month changed since the agent looked at it. Its open proposals can no longer be
          approved; ask it again.
        </p>
      ) : null}

      {run && run.proposals.length > 0 ? (
        <ul className="closing-problems agent-proposals">
          {run.proposals.map((proposal) => (
            <AgentProposalRow
              key={proposal.id}
              proposal={proposal}
              timeZone={timeZone}
              busy={busy === proposal.id}
              disabled={busy !== null}
              onDecide={(approve, note) => void decide(proposal, approve, note)}
            />
          ))}
        </ul>
      ) : null}

      {run ? (
        <p className="agent-plan-meta">
          {run.toolCalls} lookups · {run.latencyS.toFixed(1)} s · {run.model} · prompt{" "}
          {run.promptVersion}
        </p>
      ) : null}
    </section>
  );
}

function AgentProposalRow({
  proposal,
  timeZone,
  busy,
  disabled,
  onDecide,
}: {
  proposal: AgentProposalResponse;
  timeZone: string;
  busy: boolean;
  disabled: boolean;
  onDecide: (approve: boolean, note: string | null) => void;
}) {
  const [writing, setWriting] = useState(false);
  const [note, setNote] = useState("");
  const needsNote = proposal.action === "record_decision";
  const pending = proposal.status === "pending";
  const excludes = proposal.action === "exclude_session";
  const target = excludes ? (proposal.targetSession ?? proposal.session) : proposal.session;
  const decided = ["approved", "rejected", "stale"].includes(proposal.status);
  const state = pending
    ? "blocking"
    : proposal.status === "approved"
      ? "settled agent-approved"
      : proposal.status === "question"
        ? "review"
        : `agent-${proposal.status}`;

  return (
    <li className={`closing-problem ${state}`}>
      <div className="closing-problem-main">
        <div className="closing-problem-text">
          {decided ? null : <span className="closing-problem-tag">{statusTag(proposal)}</span>}
          <h3>{headline(proposal)}</h3>
          {target ? <p className="agent-proposal-session">{sessionLine(target, timeZone)}</p> : null}
          <p>{proposal.explanation}</p>
          {proposal.question ? (
            <p className="closing-problem-step">
              <strong>Question.</strong> {proposal.question}
            </p>
          ) : null}
          {proposal.decisionNote ? (
            <p className="closing-problem-step">Your note: {proposal.decisionNote}</p>
          ) : null}
        </div>
        {decided ? (
          <div className={`agent-decision ${proposal.status}`}>
            <span className="agent-decision-pill">
              <span aria-hidden="true">
                {proposal.status === "approved" ? "✓" : proposal.status === "rejected" ? "✕" : "!"}
              </span>
              {proposal.status === "approved"
                ? "Approved"
                : proposal.status === "rejected"
                  ? "Rejected"
                  : "Out of date"}
            </span>
            {proposal.decidedAt ? (
              <small>
                {proposal.decidedByName ? `${proposal.decidedByName} · ` : ""}
                {formatDay(proposal.decidedAt, timeZone)}, {formatClock(proposal.decidedAt, timeZone)}
              </small>
            ) : proposal.status === "stale" ? (
              <small>The month changed. Ask the agent again.</small>
            ) : null}
          </div>
        ) : null}
        {pending ? (
          <div className="closing-problem-action">
            <button
              type="button"
              className="primary-dashboard-action compact"
              disabled={disabled}
              onClick={() => (needsNote ? setWriting(true) : onDecide(true, null))}
            >
              {busy ? "Applying…" : needsNote ? "Accept with my reason" : "Approve"}
            </button>
            <button
              type="button"
              className="closing-secondary"
              disabled={disabled}
              onClick={() => onDecide(false, null)}
            >
              Reject
            </button>
          </div>
        ) : null}
      </div>

      {writing && pending ? (
        <form
          className="closing-decision"
          onSubmit={(event) => {
            event.preventDefault();
            onDecide(true, note.trim());
            setWriting(false);
          }}
        >
          <label htmlFor={`agent-note-${proposal.id}`}>
            Why can this be billed as it is? The agent&apos;s explanation is its evidence; the
            reason is yours, and it is kept in the history.
          </label>
          <div>
            <input
              id={`agent-note-${proposal.id}`}
              value={note}
              onChange={(event) => setNote(event.target.value)}
              placeholder="Two cars back to back; the charger's total counts both"
              minLength={3}
              required
              autoFocus
            />
            <button
              type="submit"
              className="primary-dashboard-action compact"
              disabled={disabled || note.trim().length < 3}
            >
              Save decision
            </button>
            <button type="button" className="closing-link" onClick={() => setWriting(false)}>
              Cancel
            </button>
          </div>
        </form>
      ) : null}
    </li>
  );
}
