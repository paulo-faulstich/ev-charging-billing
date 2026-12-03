"use client";

import { useEffect, useState } from "react";
import {
  listBillingPeriods,
  listSessions,
  type SessionResponse,
} from "@ev-chargeops/api-client";

import { PeriodClose } from "@/components/billing/period-close";
import type { ProblemSession } from "@/lib/billing/closing-problems";
import { PageBreadcrumb } from "@/components/shell/page-breadcrumb";
import {
  buildDashboardSummary,
  type ResponsibleConsumption,
} from "@/components/dashboard/dashboard-summary";

const apiUrl = process.env.NEXT_PUBLIC_API_URL ?? "/api";

function currentPeriod(): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    year: "numeric",
    month: "2-digit",
    timeZone: "America/Sao_Paulo",
  }).formatToParts(new Date());
  const year = parts.find((part) => part.type === "year")?.value;
  const month = parts.find((part) => part.type === "month")?.value;
  return `${year}-${month}`;
}

type Loaded = {
  periodValue: string;
  consumption: ResponsibleConsumption[];
  sessions: ProblemSession[];
};

/** The month being closed, and what it is made of.
 *
 * Conferring consumption per unit and approving the close are the same act,
 * so they belong on the same screen rather than at opposite ends of the
 * dashboard's scroll.
 */
export function ClosingWorkspace({ accessToken }: { accessToken: string }) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [failed, setFailed] = useState(false);
  // Bumped when the closing changes a session, so consumption by unit and the
  // session list the closing reads stop counting what was excluded.
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let ignore = false;

    async function load(): Promise<Loaded> {
      const [periods, sessions] = await Promise.all([
        listBillingPeriods(accessToken, { baseUrl: apiUrl }),
        listSessions(accessToken, {}, apiUrl),
      ]);
      const latest = periods.items
        .map((period) => period.periodValue)
        .sort((left, right) => right.localeCompare(left))[0];
      const summary = buildDashboardSummary(
        sessions.items as SessionResponse[],
        latest,
      );
      return {
        periodValue: latest ?? summary?.periodKey ?? currentPeriod(),
        consumption: summary?.responsibleConsumption ?? [],
        // The closing names sessions by unit and time, never by identifier.
        sessions: (sessions.items as SessionResponse[]).map((item) => ({
          id: item.id,
          unitLabel: item.unitName ?? (item.unitCode ? `Unit ${item.unitCode}` : null),
          startedAt: item.startedAt,
          endedAt: item.endedAt,
          energyKwh: item.energyKwh,
        })),
      };
    }

    void load()
      .then((result) => {
        if (!ignore) setLoaded(result);
      })
      .catch(() => {
        if (!ignore) setFailed(true);
      });

    return () => {
      ignore = true;
    };
  }, [accessToken, version]);

  return (
    <div className="closing-workspace">
      <header className="dashboard-heading">
        <div>
          <PageBreadcrumb section="Billing" current="Closing" />
          <h1>Closing</h1>
          <p>See what is in the way, resolve it, and issue the invoices.</p>
        </div>
      </header>

      {failed ? (
        <p className="invoice-status error">
          Could not load the closing.
        </p>
      ) : null}

      {loaded === null && !failed ? (
        <p className="invoice-status">Loading closing…</p>
      ) : null}

      {loaded !== null ? (
        <>
          <PeriodClose
            accessToken={accessToken}
            periodValue={loaded.periodValue}
            sessions={loaded.sessions}
            consumption={loaded.consumption}
            onSessionsChanged={() => setVersion((value) => value + 1)}
          />
        </>
      ) : null}
    </div>
  );
}
