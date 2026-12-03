/** Findings, regrouped into the problems a manager actually has.
 *
 * The closing opinion reports one finding per rule that fired. Eight
 * overlapping pairs on six nights are eight findings and, to the person who
 * has to act, one question asked six times. This module does the regrouping
 * with rules only, so the closing screen reads as a short list of things to
 * resolve whether or not a language model is available to reword them.
 *
 * Nothing here decides anything. Severity, what blocks and what is settled are
 * read from the findings exactly as the server stored them.
 */

import type {
  PersistedFindingResponse,
  ReadinessResponse,
} from "@ev-chargeops/api-client";

export type ProblemSession = {
  id: string;
  unitLabel: string | null;
  startedAt: string;
  endedAt: string;
  energyKwh: string;
};

export type ProblemPart = {
  key: string;
  label: string;
  detail: string;
  sessionIds: string[];
  openFindingIds: string[];
  settled: boolean;
};

export type ProblemAction = "assign" | "decide" | "configure" | "none";

/** Sessions a manager may leave out of billing to resolve a problem.
 *
 * Grouped as the problem groups them: one group per night for overlaps, one
 * group for a single impossible reading. A group whose findings are all
 * decided offers nothing.
 */
export type ExclusionGroup = {
  label: string;
  sessions: ProblemSession[];
};

export type ClosingProblem = {
  key: string;
  kind: "unassigned" | "overlap" | "session" | "reconciliation" | "setup";
  title: string;
  summary: string;
  /** Holds a critical finding with no decision, or a readiness blocker. */
  blocking: boolean;
  /** Had something to resolve and all of it is resolved. */
  settled: boolean;
  action: ProblemAction;
  findings: PersistedFindingResponse[];
  sessionIds: string[];
  /** Findings a decision recorded on this problem would apply to. */
  openFindingIds: string[];
  parts: ProblemPart[];
  decisionNote: string | null;
  exclusionGroups: ExclusionGroup[];
};

const SESSION_CODES = new Set([
  "POWER_EXCEEDS_RATED",
  "INVALID_INTERVAL",
  "NON_POSITIVE_ENERGY",
  "ENERGY_OUTLIER",
]);

const SETUP_BLOCKERS = new Set(["NO_EFFECTIVE_TARIFF", "NO_EFFECTIVE_POLICY"]);

const EXCLUDABLE = new Set([
  "POWER_EXCEEDS_RATED",
  "INVALID_INTERVAL",
  "NON_POSITIVE_ENERGY",
]);

// Mirrors AGGREGATE_TOLERANCE_RATIO in the closing opinion: how far the
// charger's own total may drift from the sum of sessions before it is a gap.
const AGGREGATE_TOLERANCE_RATIO = 0.01;

export type ChargerCheck = {
  /** supports: excluding brings the sessions in line with the charger.
   *  contradicts: the charger says this energy was delivered.
   *  unclear: the charger total cannot tell either way.
   *  no_reading: there is no charger total for the month. */
  verdict: "supports" | "contradicts" | "unclear" | "no_reading";
  text: string;
};

/** What the charger's own total says about leaving one session out.
 *
 * The overlap rule refuses to say which record is the duplicate. The charger
 * total is independent evidence: a real duplicate makes the sessions add up to
 * more than the charger delivered, so excluding it closes the gap; a real
 * charge excluded by mistake opens one. This is the same arithmetic the
 * opinion runs after the exclusion, shown before the manager commits to it.
 */
export function chargerCheck(
  energyKwh: string,
  readiness: Pick<ReadinessResponse, "aggregateEnergyKwh" | "periodEnergyKwh">,
): ChargerCheck {
  if (readiness.aggregateEnergyKwh == null) {
    return {
      verdict: "no_reading",
      text: "The charger's own total for the month was not imported, so nothing independent confirms which record is wrong.",
    };
  }
  const charger = Number(readiness.aggregateEnergyKwh);
  const before = Number(readiness.periodEnergyKwh);
  const after = before - Number(energyKwh);
  const gapBefore = charger - before;
  const gapAfter = charger - after;
  const fitsBefore = Math.abs(gapBefore) <= before * AGGREGATE_TOLERANCE_RATIO;
  const fitsAfter = Math.abs(gapAfter) <= after * AGGREGATE_TOLERANCE_RATIO;

  if (fitsAfter && !fitsBefore) {
    return {
      verdict: "supports",
      text: `The charger reports ${formatEnergy(charger)} for the month. Without this session the sessions add up to ${formatEnergy(after)}, within tolerance of it. That is what a duplicate looks like.`,
    };
  }
  if (!fitsAfter && gapAfter > 0) {
    return {
      verdict: "contradicts",
      text: `The charger reports ${formatEnergy(charger)} for the month${
        fitsBefore ? ", which matches the sessions as they are" : ""
      }. Without this session they would add up to ${formatEnergy(after)}, ${formatEnergy(gapAfter)} short: the charger says this energy was delivered.`,
    };
  }
  return {
    verdict: "unclear",
    text: `The charger reports ${formatEnergy(charger)} for the month. With or without this session the comparison does not single it out, so the charger total cannot tell which record is wrong.`,
  };
}

function isOpen(finding: PersistedFindingResponse): boolean {
  return finding.resolvedAt === null;
}

function blocks(findings: PersistedFindingResponse[]): boolean {
  return findings.some((item) => item.severity === "critical" && isOpen(item));
}

function settledBy(findings: PersistedFindingResponse[]): boolean {
  return (
    findings.length > 0 &&
    findings.every((item) => item.severity === "info" || !isOpen(item))
  );
}

function noteOf(findings: PersistedFindingResponse[]): string | null {
  const decided = findings.find((item) => item.resolutionNote);
  if (!decided) return null;
  return decided.resolvedByName
    ? `${decided.resolvedByName}: ${decided.resolutionNote}`
    : decided.resolutionNote;
}

export function formatEnergy(value: string | number): string {
  return `${Number(value).toLocaleString("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })} kWh`;
}

export function formatDay(iso: string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    timeZone,
  }).format(new Date(iso));
}

export function formatClock(iso: string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-US", {
    hour: "numeric",
    minute: "2-digit",
    timeZone,
  }).format(new Date(iso));
}

function formatDuration(hours: number): string {
  const minutes = Math.round(hours * 60);
  if (minutes < 60) return `${minutes} minutes`;
  const whole = Math.floor(minutes / 60);
  const rest = minutes % 60;
  const hourWord = whole === 1 ? "hour" : "hours";
  return rest === 0 ? `${whole} ${hourWord}` : `${whole} ${hourWord} ${rest} min`;
}

function listOf(items: string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

function who(session: ProblemSession | undefined): string {
  return session?.unitLabel ?? "an unassigned session";
}

/** Sessions that overlap, directly or through a third one, form one night. */
function overlapClusters(findings: PersistedFindingResponse[]): string[][] {
  const parent = new Map<string, string>();
  const find = (id: string): string => {
    const up = parent.get(id) ?? id;
    if (up === id) return id;
    const root = find(up);
    parent.set(id, root);
    return root;
  };
  for (const finding of findings) {
    const current = finding.chargingSessionId;
    const previous = finding.evidence.previous_session;
    if (!current || !previous) continue;
    if (!parent.has(current)) parent.set(current, current);
    if (!parent.has(previous)) parent.set(previous, previous);
    parent.set(find(current), find(previous));
  }
  const clusters = new Map<string, string[]>();
  for (const id of parent.keys()) {
    const root = find(id);
    clusters.set(root, [...(clusters.get(root) ?? []), id]);
  }
  return [...clusters.values()];
}

function overlapProblem(
  findings: PersistedFindingResponse[],
  sessions: Map<string, ProblemSession>,
  timeZone: string,
): ClosingProblem {
  const parts = overlapClusters(findings)
    .map((ids) => {
      const members = ids
        .map((id) => sessions.get(id))
        .filter((item): item is ProblemSession => item !== undefined)
        .sort((a, b) => a.startedAt.localeCompare(b.startedAt));
      const own = findings.filter(
        (item) =>
          item.chargingSessionId != null && ids.includes(item.chargingSessionId),
      );
      const firstStart =
        members[0]?.startedAt ?? own[0]?.evidence.previous_start ?? "";
      return {
        key: [...ids].sort().join("+"),
        sortKey: firstStart,
        label: firstStart ? formatDay(firstStart, timeZone) : "Unknown date",
        detail:
          members.length > 0
            ? listOf(
                members.map(
                  (item) =>
                    `${who(item)} from ${formatClock(item.startedAt, timeZone)} to ${formatClock(item.endedAt, timeZone)} (${formatEnergy(item.energyKwh)})`,
                ),
              )
            : "Two sessions recorded at the same time.",
        sessionIds: ids,
        openFindingIds: own.filter(isOpen).map((item) => item.id),
        settled: settledBy(own),
      };
    })
    .sort((a, b) => a.sortKey.localeCompare(b.sortKey));

  const nights = parts.length;
  return {
    key: "overlap",
    kind: "overlap",
    title:
      nights === 1
        ? "Two cars on one charger at the same time"
        : `${nights} nights with two cars on one charger`,
    summary: `${listOf(parts.map((part) => part.label))}. One charger serves one car at a time, so one record on each night is a duplicate or a metering fault. The data cannot tell which.`,
    blocking: blocks(findings),
    settled: settledBy(findings),
    action: "decide",
    findings,
    sessionIds: parts.flatMap((part) => part.sessionIds),
    openFindingIds: findings.filter(isOpen).map((item) => item.id),
    parts: parts.map((part) => ({
      key: part.key,
      label: part.label,
      detail: part.detail,
      sessionIds: part.sessionIds,
      openFindingIds: part.openFindingIds,
      settled: part.settled,
    })),
    decisionNote: noteOf(findings),
    exclusionGroups: parts
      .filter((part) => part.openFindingIds.length > 0)
      .map((part) => ({
        label: part.label,
        sessions: part.sessionIds
          .map((id) => sessions.get(id))
          .filter((item): item is ProblemSession => item !== undefined)
          .sort((a, b) => a.startedAt.localeCompare(b.startedAt)),
      }))
      .filter((group) => group.sessions.length > 0),
  };
}

function sessionProblem(
  sessionId: string,
  findings: PersistedFindingResponse[],
  sessions: Map<string, ProblemSession>,
  timeZone: string,
): ClosingProblem {
  const session = sessions.get(sessionId);
  const codes = new Set(findings.map((item) => item.code));
  const when = session ? `on ${formatDay(session.startedAt, timeZone)}` : "";
  const unit = session?.unitLabel ? `${session.unitLabel}, ` : "";
  let title = "One session needs a look";
  let summary = findings[0]?.explanation ?? "";

  if (codes.has("INVALID_INTERVAL")) {
    title = "A session with impossible times";
    summary = `${unit}${when}: the recorded end is not after the start${
      codes.has("NON_POSITIVE_ENERGY") ? " and no energy was recorded" : ""
    }. The times cannot be trusted.`;
  } else if (codes.has("NON_POSITIVE_ENERGY")) {
    title = "A session that recorded no energy";
    summary = `${unit}${when}: the charger logged a session and delivered nothing, or delivered energy it did not meter.`;
  } else if (codes.has("POWER_EXCEEDS_RATED")) {
    const evidence = findings.find(
      (item) => item.code === "POWER_EXCEEDS_RATED",
    )?.evidence;
    title = "A session the charger could not have delivered";
    summary = evidence
      ? `${unit}${when}: ${formatEnergy(evidence.energy_kwh)} in ${formatDuration(Number(evidence.duration_h))} on a charger rated ${Number(evidence.rated_power_kw)} kW. Likely a clock or meter error.`
      : summary;
  } else if (codes.has("ENERGY_OUTLIER")) {
    const evidence = findings.find(
      (item) => item.code === "ENERGY_OUTLIER",
    )?.evidence;
    title = `A session far from ${session?.unitLabel ?? "the unit"}'s usual`;
    summary = evidence
      ? `${when ? `${when[0].toUpperCase()}${when.slice(1)}: ` : ""}${formatEnergy(evidence.energy_kwh)}, where this unit usually charges about ${formatEnergy(evidence.unit_median_kwh)}. Could be a long trip or a guest's car. Worth a look before billing.`
      : summary;
  }

  summary = summary.trim();
  return {
    key: `session:${sessionId}`,
    kind: "session",
    title,
    summary: summary ? `${summary[0].toUpperCase()}${summary.slice(1)}` : summary,
    blocking: blocks(findings),
    settled: settledBy(findings),
    action: "decide",
    findings,
    sessionIds: [sessionId],
    openFindingIds: findings.filter(isOpen).map((item) => item.id),
    parts: [],
    decisionNote: noteOf(findings),
    // An outlier is a warning about a real charge: it is looked at, not
    // excluded. Only a reading the rules call impossible can be left out.
    exclusionGroups:
      session && findings.some((item) => isOpen(item) && EXCLUDABLE.has(item.code))
        ? [{ label: formatDay(session.startedAt, timeZone), sessions: [session] }]
        : [],
  };
}

export function buildClosingProblems(
  findings: PersistedFindingResponse[],
  readiness: ReadinessResponse,
  sessions: Map<string, ProblemSession>,
  timeZone: string,
): ClosingProblem[] {
  const problems: ClosingProblem[] = [];

  // Unassigned energy is read from the period itself, not from the finding:
  // assigning a session fixes it at once, while the finding stays as written
  // until the analysis runs again.
  const unassigned = findings.filter((item) => item.code === "UNASSIGNED_ENERGY");
  const pendingEnergy =
    Number(readiness.periodEnergyKwh) - Number(readiness.billableEnergyKwh);
  if (readiness.pendingCount > 0) {
    problems.push({
      key: "unassigned",
      kind: "unassigned",
      title:
        readiness.pendingCount === 1
          ? "1 session has no unit"
          : `${readiness.pendingCount} sessions have no unit`,
      summary: `${formatEnergy(pendingEnergy)} that nobody would be billed for. Assign each session to the unit that used the charger.`,
      blocking: true,
      settled: false,
      action: "assign",
      findings: unassigned,
      sessionIds: [],
      openFindingIds: [],
      parts: [],
      decisionNote: null,
      exclusionGroups: [],
    });
  }

  const overlaps = findings.filter((item) => item.code === "DUPLICATE_SUSPECT");
  if (overlaps.length > 0) {
    problems.push(overlapProblem(overlaps, sessions, timeZone));
  }

  const bySession = new Map<string, PersistedFindingResponse[]>();
  for (const finding of findings) {
    if (!SESSION_CODES.has(finding.code) || !finding.chargingSessionId) continue;
    bySession.set(finding.chargingSessionId, [
      ...(bySession.get(finding.chargingSessionId) ?? []),
      finding,
    ]);
  }
  for (const [sessionId, own] of bySession) {
    problems.push(sessionProblem(sessionId, own, sessions, timeZone));
  }

  const mismatch = findings.filter((item) => item.code === "AGGREGATE_MISMATCH");
  if (mismatch.length > 0) {
    const evidence = mismatch[0].evidence;
    const difference = Number(evidence.difference_kwh);
    problems.push({
      key: "reconciliation",
      kind: "reconciliation",
      title: "The charger and the sessions do not add up",
      summary:
        difference >= 0
          ? `The charger reports ${formatEnergy(Math.abs(difference))} more than the imported sessions. A session may be missing from the import.`
          : `The imported sessions hold ${formatEnergy(Math.abs(difference))} more than the charger reports. A session may have been imported twice.`,
      blocking: false,
      settled: settledBy(mismatch),
      action: "decide",
      findings: mismatch,
      sessionIds: [],
      openFindingIds: mismatch.filter(isOpen).map((item) => item.id),
      parts: [],
      decisionNote: noteOf(mismatch),
      exclusionGroups: [],
    });
  }

  for (const blocker of readiness.blockers) {
    if (!SETUP_BLOCKERS.has(blocker.code)) continue;
    problems.push({
      key: `setup:${blocker.code}`,
      kind: "setup",
      title: blocker.detail,
      summary: "This is configured once for the site, not per month.",
      blocking: true,
      settled: false,
      action: "configure",
      findings: [],
      sessionIds: [],
      openFindingIds: [],
      parts: [],
      decisionNote: null,
      exclusionGroups: [],
    });
  }

  // What blocks comes first; what is already settled goes last.
  const rank = (problem: ClosingProblem): number =>
    problem.settled ? 2 : problem.blocking ? 0 : 1;
  return problems.sort((a, b) => rank(a) - rank(b));
}

/** The one sentence the header says when no model wrote a better one. */
export function plainSentence(problems: ClosingProblem[]): string {
  const open = problems.filter((item) => !item.settled);
  if (open.length === 0) {
    return "Nothing is in the way of closing this month.";
  }
  const titles = open.map((item, index) =>
    index === 0 ? item.title : `${item.title[0].toLowerCase()}${item.title.slice(1)}`,
  );
  return `${listOf(titles)}.`;
}
