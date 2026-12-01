import logging
from calendar import month_name
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from app.modules.billing.application.ports import BillingRepository
from app.modules.billing.domain.brief import (
    ALGORITHM_VERSION,
    ClosingBrief,
    brief_context,
    can_close,
    check_brief,
    is_current,
)
from app.modules.billing.domain.errors import (
    AssistantFailed,
    AssistantNotConfigured,
    BillingForbidden,
    OpinionRequired,
    OpinionStale,
)
from app.modules.billing.domain.opinion import analyze_period
from app.modules.billing.domain.period import BillingPeriodView
from app.modules.identity.domain.auth import OrganizationRole, OrganizationScope

MAX_ATTEMPTS = 2

# A refused brief is invisible to the manager by design. It must not be
# invisible to whoever operates the service: every refusal is logged with its
# reasons, which name findings, fields and numbers and never quote the brief.
logger = logging.getLogger(__name__)


def period_label(period_value: str) -> str:
    """`2026-07` as a person says it: July 2026."""
    year, month = period_value.split("-")
    return f"{month_name[int(month)]} {year}"


@dataclass(frozen=True, slots=True)
class BriefDraft:
    """What the model returned, before anyone decided it may be shown."""

    payload: Any
    model: str
    prompt_sha256: str
    error: str | None = None


class BriefWriter(Protocol):
    async def write(self, context: dict[str, Any]) -> BriefDraft: ...


@dataclass(frozen=True, slots=True)
class WrittenBrief:
    brief: ClosingBrief
    run_id: UUID
    model: str
    prompt_version: str
    attempts: int


class ReadClosingBrief:
    """Return the brief already written for the period, if it still holds.

    Writing a brief costs a model call; reading one must not. The stored brief
    is shown again only when the data it read is unchanged and it still passes
    the same check a new brief would have to pass against the findings as they
    stand now. Recording a decision or assigning a session therefore retires
    it, and the screen falls back to the opinion until a new one is written.
    """

    def __init__(self, repository: BillingRepository) -> None:
        self.repository = repository

    async def execute(
        self, scope: OrganizationScope, period_id: UUID
    ) -> tuple[BillingPeriodView, WrittenBrief] | None:
        if scope.role is not OrganizationRole.MANAGER:
            raise BillingForbidden
        period = await self.repository.get_period(scope.organization_id, period_id)
        stored = await self.repository.latest_brief(scope.organization_id, period_id)
        if stored is None:
            return None
        dataset = await self.repository.load_opinion_dataset(
            scope.organization_id, period
        )
        opinion = analyze_period(dataset)
        findings = await self.repository.list_findings(scope.organization_id, period_id)
        if stored.dataset_checksum != opinion.dataset_checksum or not is_current(
            opinion, findings
        ):
            return None
        context = brief_context(
            period_label=period_label(period.period_value),
            nominal_power_kw=str(dataset.nominal_power_kw),
            opinion=opinion,
            findings=findings,
            sessions=dataset.sessions,
            time_zone=period.timezone,
        )
        if check_brief(stored.payload, findings=findings, context=context):
            return None
        return period, WrittenBrief(
            brief=ClosingBrief.from_payload(stored.payload),
            run_id=stored.run_id,
            model=stored.model,
            prompt_version=ALGORITHM_VERSION,
            attempts=0,
        )


class WriteClosingBrief:
    """Have a model explain the period's opinion, and gate what it says.

    The brief is never trusted on its own word. It is written from the stored
    findings, checked against them, and recorded as a run with the model, the
    prompt and the dataset it read, so the same brief can be traced later. A
    draft that fails the check is asked for once more and then given up on:
    showing no brief is always safe, because the opinion is still on screen.
    """

    def __init__(
        self, repository: BillingRepository, writer: BriefWriter | None
    ) -> None:
        self.repository = repository
        self.writer = writer

    async def execute(
        self, scope: OrganizationScope, period_id: UUID
    ) -> tuple[BillingPeriodView, WrittenBrief]:
        if scope.role is not OrganizationRole.MANAGER:
            raise BillingForbidden
        period = await self.repository.get_period(scope.organization_id, period_id)
        if self.writer is None:
            raise AssistantNotConfigured

        if not await self.repository.has_opinion(scope.organization_id, period_id):
            raise OpinionRequired
        dataset = await self.repository.load_opinion_dataset(
            scope.organization_id, period
        )
        opinion = analyze_period(dataset)
        findings = await self.repository.list_findings(scope.organization_id, period_id)
        if not is_current(opinion, findings):
            raise OpinionStale

        context = brief_context(
            period_label=period_label(period.period_value),
            nominal_power_kw=str(dataset.nominal_power_kw),
            opinion=opinion,
            findings=findings,
            sessions=dataset.sessions,
            time_zone=period.timezone,
        )
        problems: list[str] = []
        for attempt in range(1, MAX_ATTEMPTS + 1):
            draft = await self.writer.write(context)
            if draft.error is not None:
                problems = [draft.error]
                logger.warning(
                    "closing brief for period %s, attempt %d of %d: %s",
                    period_id,
                    attempt,
                    MAX_ATTEMPTS,
                    draft.error,
                )
                continue
            problems = check_brief(draft.payload, findings=findings, context=context)
            if problems:
                logger.warning(
                    "closing brief for period %s, attempt %d of %d refused: %s",
                    period_id,
                    attempt,
                    MAX_ATTEMPTS,
                    "; ".join(problems),
                )
                continue
            brief = ClosingBrief.from_payload(draft.payload)
            run_id = await self.repository.record_brief(
                scope.organization_id,
                period,
                algorithm_version=ALGORITHM_VERSION,
                parameters={
                    "model": draft.model,
                    "prompt_sha256": draft.prompt_sha256,
                    "attempts": attempt,
                    "opinion_algorithm_version": opinion.algorithm_version,
                    "brief": draft.payload,
                },
                dataset_checksum=opinion.dataset_checksum,
                sample_size=opinion.sample_size,
                conclusion="can_close" if can_close(findings) else "cannot_close",
                severity=opinion.severity.value,
                confidence=opinion.confidence.value,
                headline=brief.headline,
            )
            return period, WrittenBrief(
                brief=brief,
                run_id=run_id,
                model=draft.model,
                prompt_version=ALGORITHM_VERSION,
                attempts=attempt,
            )
        raise AssistantFailed(tuple(problems))
