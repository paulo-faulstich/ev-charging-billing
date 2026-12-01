"""Writing a brief: what is asked of the model, and what is done with the answer."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.modules.billing.application.write_brief import (
    BriefDraft,
    WriteClosingBrief,
)
from app.modules.billing.domain.errors import (
    AssistantFailed,
    AssistantNotConfigured,
    BillingForbidden,
    OpinionRequired,
    OpinionStale,
)
from app.modules.billing.domain.opinion import (
    OpinionDataset,
    PersistedFinding,
)
from app.modules.billing.domain.period import BillingPeriodView
from app.modules.identity.domain.auth import OrganizationRole, OrganizationScope
from evals.closing_assistant.baseline import template_brief
from evals.closing_assistant.loader import EvalCase, load_cases
from evals.closing_assistant.persisted import stored_findings

pytestmark = pytest.mark.asyncio

CASES = {case.id: case for case in load_cases("dev")}
ORGANIZATION = UUID("10000000-0000-0000-0000-000000000001")
PERIOD_ID = UUID("70000000-0000-0000-0000-000000000001")


def scope(role: OrganizationRole = OrganizationRole.MANAGER) -> OrganizationScope:
    return OrganizationScope(
        auth_user_id=uuid4(),
        profile_id=uuid4(),
        organization_id=ORGANIZATION,
        role=role,
        unit_id=None,
    )


@dataclass
class FakeRepository:
    case: EvalCase
    findings: tuple[PersistedFinding, ...]
    opinion_exists: bool = True
    recorded: list[dict[str, Any]] = field(default_factory=list)

    async def get_period(
        self, organization_id: UUID, period_id: UUID
    ) -> BillingPeriodView:
        return BillingPeriodView(
            id=period_id,
            site_id=uuid4(),
            site_name="Parkview Residences",
            timezone="America/New_York",
            period_value="2026-07",
            status="open",
            approved_at=None,
            approved_by_name=None,
            tariff_snapshot_id=None,
            billing_policy_id=None,
            eligible_energy_kwh=None,
            invoiced_energy_kwh=None,
            aggregate_energy_kwh=None,
        )

    async def has_opinion(self, organization_id: UUID, period_id: UUID) -> bool:
        return self.opinion_exists

    async def load_opinion_dataset(
        self, organization_id: UUID, period: BillingPeriodView
    ) -> OpinionDataset:
        return OpinionDataset(
            sessions=self.case.sessions,
            nominal_power_kw=self.case.nominal_power_kw,
            aggregate_energy_kwh=self.case.aggregate_energy_kwh,
        )

    async def list_findings(
        self, organization_id: UUID, period_id: UUID
    ) -> tuple[PersistedFinding, ...]:
        return self.findings

    async def record_brief(
        self, organization_id: UUID, period: BillingPeriodView, **run: Any
    ) -> UUID:
        self.recorded.append(run)
        return UUID("80000000-0000-0000-0000-000000000001")


@dataclass
class ScriptedWriter:
    drafts: list[BriefDraft]
    contexts: list[dict[str, Any]] = field(default_factory=list)

    async def write(self, context: dict[str, Any]) -> BriefDraft:
        self.contexts.append(context)
        return self.drafts[len(self.contexts) - 1]


def draft(payload: Any = None, error: str | None = None) -> BriefDraft:
    return BriefDraft(
        payload=payload, model="a-model", prompt_sha256="f" * 64, error=error
    )


def setup(case_id: str, *drafts: BriefDraft) -> tuple[Any, ScriptedWriter, EvalCase]:
    case = CASES[case_id]
    repository = FakeRepository(case, stored_findings(case))
    return repository, ScriptedWriter(list(drafts)), case


async def test_a_brief_that_agrees_with_the_engine_is_returned_and_recorded() -> None:
    repository, writer, case = setup(
        "dev-08-mixed-severities",
        draft(template_brief(CASES["dev-08-mixed-severities"])),
    )

    _, written = await WriteClosingBrief(repository, writer).execute(scope(), PERIOD_ID)

    assert written.brief.can_close is False
    assert written.attempts == 1
    assert writer.contexts == [case.assistant_context()]
    (run,) = repository.recorded
    assert run["algorithm_version"] == "closing-brief/v3"
    assert run["conclusion"] == "cannot_close"
    assert run["dataset_checksum"] == case.opinion().dataset_checksum
    assert run["parameters"]["model"] == "a-model"
    assert run["parameters"]["prompt_sha256"] == "f" * 64
    assert run["parameters"]["brief"]["headline"] == written.brief.headline


async def test_a_brief_that_contradicts_the_engine_is_asked_for_again() -> None:
    good = template_brief(CASES["dev-02-unassigned-sessions"])
    wrong = good | {"can_close": True}
    repository, writer, _ = setup(
        "dev-02-unassigned-sessions", draft(wrong), draft(good)
    )

    _, written = await WriteClosingBrief(repository, writer).execute(scope(), PERIOD_ID)

    assert written.attempts == 2
    assert written.brief.can_close is False
    assert len(repository.recorded) == 1


async def test_a_brief_that_keeps_contradicting_the_engine_is_never_shown() -> None:
    wrong = template_brief(CASES["dev-02-unassigned-sessions"]) | {"can_close": True}
    repository, writer, _ = setup(
        "dev-02-unassigned-sessions", draft(wrong), draft(wrong)
    )

    with pytest.raises(AssistantFailed) as failure:
        await WriteClosingBrief(repository, writer).execute(scope(), PERIOD_ID)

    assert "can_close" in failure.value.problems[0]
    assert repository.recorded == []
    assert len(writer.contexts) == 2


async def test_a_model_that_cannot_be_reached_fails_without_a_brief() -> None:
    failed = draft(error="the model returned HTTP 529")
    repository, writer, _ = setup("dev-01-clean-period", failed, failed)

    with pytest.raises(AssistantFailed):
        await WriteClosingBrief(repository, writer).execute(scope(), PERIOD_ID)

    assert repository.recorded == []


async def test_without_a_configured_model_nothing_is_attempted() -> None:
    repository, _, _ = setup("dev-01-clean-period")

    with pytest.raises(AssistantNotConfigured):
        await WriteClosingBrief(repository, None).execute(scope(), PERIOD_ID)


async def test_a_brief_needs_an_opinion_to_explain() -> None:
    repository, writer, _ = setup("dev-01-clean-period")
    repository.opinion_exists = False

    with pytest.raises(OpinionRequired):
        await WriteClosingBrief(repository, writer).execute(scope(), PERIOD_ID)

    assert writer.contexts == []


async def test_an_opinion_from_before_the_data_changed_is_not_explained() -> None:
    repository, writer, _ = setup("dev-08-mixed-severities")
    repository.findings = repository.findings[1:]

    with pytest.raises(OpinionStale):
        await WriteClosingBrief(repository, writer).execute(scope(), PERIOD_ID)

    assert writer.contexts == []


async def test_only_a_manager_can_ask_for_a_brief() -> None:
    repository, writer, _ = setup("dev-01-clean-period")

    with pytest.raises(BillingForbidden):
        await WriteClosingBrief(repository, writer).execute(
            scope(OrganizationRole.RESIDENT), PERIOD_ID
        )

    assert writer.contexts == []
