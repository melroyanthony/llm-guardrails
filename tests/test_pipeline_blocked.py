"""Output blocks stay visible, and restore runs after custom output guards."""

from __future__ import annotations

from fastapi.testclient import TestClient

import api.main as main
from llm_guardrails.guards import Guard, GuardContext, GuardRegistry, GuardResult, GuardStage
from llm_guardrails.pipeline import GuardrailsPipeline


class BlockPlaceholder(Guard):
    """Block when the reply still holds a placeholder."""

    name = "block_placeholder"
    stage = GuardStage.OUTPUT

    def __init__(self) -> None:
        self.seen: list[str] = []

    def check(self, text: str, *, context: GuardContext) -> GuardResult:
        del context
        self.seen.append(text)
        found = "<<EMAIL_1>>" in text
        return GuardResult(
            name=self.name,
            passed=not found,
            blocks=found,
            text=text,
            reason="placeholder" if found else "",
        )


def test_custom_output_guard_runs_before_restore_and_sets_blocked() -> None:
    pipeline = GuardrailsPipeline()
    guard = BlockPlaceholder()
    pipeline.register(guard)
    pre = pipeline.pre_process("Email alice@example.com please.")
    post = pipeline.post_process(pre.sanitised_text, pre.pii_mapping)
    assert pipeline.registry.names()[-2:] == ["block_placeholder", "pii_restore"]
    assert guard.seen == [pre.sanitised_text]
    assert "alice@example.com" not in guard.seen[0]
    assert post.blocked is True
    assert post.final_text == pre.sanitised_text
    assert "alice@example.com" not in post.final_text


def test_custom_output_guard_without_restore_still_appends() -> None:
    pipeline = GuardrailsPipeline(registry=GuardRegistry())
    pipeline.register(BlockPlaceholder())
    assert pipeline.registry.names() == ["block_placeholder"]


def test_full_route_propagates_output_block() -> None:
    main.reset_for_tests()
    client = TestClient(main.app)
    pipeline = main.get_pipeline()
    pipeline.register(BlockPlaceholder())
    response = client.post(
        "/guard/full",
        json={"text": "Email alice@example.com please."},
    )
    body = response.json()
    assert response.status_code == 200
    assert body["blocked"] is True
    assert "alice@example.com" not in body["output_guard"]["final_text"]
    assert "<<EMAIL_1>>" in body["output_guard"]["final_text"]


def test_stream_results_hide_held_secret_and_pii_prefixes() -> None:
    email = "alice@example.com"
    secret = "AKIA" + "IOSFODNN7EXAMPLE"
    pipeline = GuardrailsPipeline(redact_output=True)
    chunks = ["mail ", email[:5], email[5:], " key ", secret[:4], secret[4:]]
    events = list(pipeline.stream_output(chunks))
    prefixes = [email[:n] for n in range(4, len(email) + 1)]
    prefixes += [secret[:n] for n in range(4, len(secret) + 1)]
    for event in events:
        for result in event.results:
            for prefix in prefixes:
                assert prefix not in result.text
        for prefix in prefixes:
            assert prefix not in event.chunk
    assert email not in events[-1].text
    assert secret not in events[-1].text
