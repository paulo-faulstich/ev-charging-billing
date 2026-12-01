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
        )
        session_ids = frozenset(item["session_id"] for item in context["sessions"])

        problems: list[str] = []
        for attempt in range(1, MAX_ATTEMPTS + 1):
            draft = await self.writer.write(context)
            if draft.error is not None:
                problems = [draft.error]
                continue
            problems = check_brief(
                draft.payload, findings=findings, session_ids=session_ids
            )
            if problems:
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
