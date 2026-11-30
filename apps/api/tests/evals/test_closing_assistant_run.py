"""The runner, exercised without a network."""

import json

import pytest

from evals.closing_assistant.loader import EvalCase, load_cases
from evals.closing_assistant.run import (
    BRIEF_SCHEMA,
    Completion,
    cost_usd,
    load_prices,
    load_prompt,
    main,
    regrade,
    render,
    run,
    template_complete,
)

DEV = load_cases("dev")


def test_the_template_baseline_gets_the_structure_right_and_the_prose_wrong() -> None:
    report = run(DEV, template_complete, model="template", prompt_version="v1")
    by_check = report["summary"]["by_check"]

    for name in ("schema", "close_verdict", "coverage", "blocking_flags"):
        assert by_check[name] == len(DEV)
    assert by_check["valid_action"] == len(DEV)
    assert by_check["case_assertions"] < len(DEV)
    assert report["summary"]["cost_per_brief_usd"] is None


def test_a_failed_call_fails_the_case_and_keeps_the_reason() -> None:
    def broken(case: EvalCase) -> Completion:
        return Completion(brief=None, latency_s=0.5, error="HTTP 529: overloaded")

    report = run(DEV[:1], broken, model="claude-haiku-5-5", prompt_version="v1")

    assert report["summary"]["passed"] == 0
    assert report["results"][0]["failed_checks"] == [
        {"name": "response", "passed": False, "detail": "HTTP 529: overloaded"}
    ]
    assert "HTTP 529" in render(report)


def test_cost_comes_from_the_price_table() -> None:
    price = load_prices()["claude-sonnet-5-5"]

    assert cost_usd("claude-sonnet-5-5", 1_000_000, 0) == price["input_per_mtok"]
    assert cost_usd("claude-sonnet-5-5", 0, 1_000_000) == price["output_per_mtok"]
    assert cost_usd("a-model-with-no-price", 10, 10) is None


def test_a_model_run_records_which_prompt_it_used() -> None:
    def echo(case: EvalCase) -> Completion:
        return Completion(
            brief=template_complete(case).brief,
            latency_s=1.0,
            input_tokens=2000,
            output_tokens=300,
        )

    report = run(DEV, echo, model="claude-haiku-5-5", prompt_version="v1")

    assert len(report["prompt_sha256"]) == 64
    assert report["algorithm_version"] == "closing-opinion/1.0.0"
    assert report["summary"]["cost_per_brief_usd"] > 0
    assert report["summary"]["latency_p50_s"] == 1.0


def test_the_test_split_does_not_run_by_accident(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--split", "test", "--no-save"]) == 2
    assert "held out" in capsys.readouterr().err


def test_a_model_run_without_a_key_stops_before_calling(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    assert main(["--model", "claude-haiku-5-5", "--no-save"]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_the_schema_sent_to_the_api_closes_every_object() -> None:
    def objects(node: object) -> list[dict[str, object]]:
        if isinstance(node, dict):
            found = [node] if node.get("type") == "object" else []
            return found + [item for value in node.values() for item in objects(value)]
        return []

    assert all(item["additionalProperties"] is False for item in objects(BRIEF_SCHEMA))
    assert json.dumps(BRIEF_SCHEMA)


def test_the_prompt_never_names_an_evaluation_case() -> None:
    prompt = load_prompt("v1")

    for case in [*DEV, *load_cases("test")]:
        assert case.id not in prompt
        assert case.title not in prompt
        for label in {item.unit_label for item in case.sessions if item.unit_label}:
            assert label not in prompt


def test_a_rejected_key_stops_the_run_at_the_first_case() -> None:
    calls = []

    def rejected(case: EvalCase) -> Completion:
        calls.append(case.id)
        return Completion(
            brief=None, latency_s=0.1, error="HTTP 401: invalid x-api-key"
        )

    with pytest.raises(SystemExit, match="rejected the key"):
        run(DEV, rejected, model="claude-haiku-5-5", prompt_version="v1")

    assert len(calls) == 1


def test_every_prompt_version_keeps_clear_of_the_cases() -> None:
    for version in ("v1", "v2", "v3"):
        prompt = load_prompt(version)
        for case in [*DEV, *load_cases("test")]:
            assert case.id not in prompt


def test_regrading_keeps_the_briefs_and_what_they_cost() -> None:
    def echo(case: EvalCase) -> Completion:
        return Completion(
            brief=template_complete(case).brief,
            latency_s=2.0,
            input_tokens=1000,
            output_tokens=100,
        )

    first = run(DEV, echo, model="claude-haiku-5-5", prompt_version="v1")
    again = regrade(first)

    assert [item["brief"] for item in again["results"]] == [
        item["brief"] for item in first["results"]
    ]
    assert again["summary"] == first["summary"]
    assert again["ran_at"] == first["ran_at"]
    assert again["prompt_sha256"] == first["prompt_sha256"]
