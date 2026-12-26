"""Answer controls must use only evidence that belongs to the primary world."""

from dataclasses import replace

import pytest

from robothor.memory import eval_answer as answers
from robothor.memory import eval_bench as bench
from robothor.memory import eval_systems as systems
from robothor.memory.eval_world import generate_world
from robothor.memory.eval_world_seed import WORLD_TENANT, SeededWorld, shadow_tenant_for


@pytest.fixture(scope="module")
def handle():
    async def no_embedding(text):
        pytest.fail("A control must never call the embedder")

    return systems.WorldHandle(
        generate_world(1, size="small"),
        SeededWorld(tenant_ids=()),
        WORLD_TENANT,
        shadow_tenant_for(WORLD_TENANT),
        no_embedding,
    )


async def test_no_memory_ignores_all_labels_and_does_not_ingest(handle):
    (system,) = systems.make_systems(["no_memory"])
    assert not bench.needs_database(["no_memory"])
    bundle = await system.retrieve(handle.world.cases[0], world_handle=handle, token_budget=32)
    assert not bundle.items and bundle.abstained and not bundle.equal_budget
    assert not system.from_benchmark(None, None).items


async def test_evidence_uses_original_text_without_gold_or_budget_truncation(handle):
    (system,) = systems.make_systems(["evidence_only"])
    fact = handle.world.facts[0]
    turn = handle.world.conversations[0].sessions[0].turns[0]
    case = replace(
        handle.world.cases[0],
        supporting_ids=(turn.id, fact.id, turn.id),
        gold=("never include answer labels",),
    )
    bundle = await system.retrieve(case, world_handle=handle, token_budget=1)
    assert [i.id for i in bundle.items] == [turn.id, fact.id]
    assert [i.kind for i in bundle.items] == ["turn", "fact"]
    assert [i.rank for i in bundle.items] == [1, 2]
    assert turn.text in bundle.items[0].text and turn.at[:10] in bundle.items[0].text
    assert fact.text == bundle.items[1].text
    assert bundle.tokens > 1 and bundle.budget is None and not bundle.equal_budget
    assert case.gold[0] not in str(answers.build_answer_messages(case.question, bundle))


async def test_evidence_is_empty_for_abstention_and_rejects_missing_support(handle):
    (system,) = systems.make_systems(["evidence_only"])
    case = replace(handle.world.cases[0], supporting_ids=())
    bundle = await system.retrieve(case, world_handle=handle, token_budget=1)
    assert bundle.abstained
    assert handle.world.shadow is not None
    foreign_id = handle.world.shadow.facts[0].id
    assert foreign_id not in {f.id for f in handle.world.facts}
    for missing in ("missing", foreign_id):
        with pytest.raises(ValueError, match="support"):
            await system.retrieve(
                replace(case, supporting_ids=(missing,)), world_handle=handle, token_budget=80
            )


@pytest.mark.parametrize("delivered", ["", "only the redacted tool output"])
def test_answer_sees_the_delivered_message_even_when_empty(delivered):
    item = systems.ContextItem("row:1", "fact", "undelivered", 2, 1)
    bundle = systems.ContextBundle("search_memory_tool", (item,), None, False, False, 0, delivered)
    text = answers.build_answer_messages("question", bundle)[1]["content"]
    assert "undelivered" not in text
    assert delivered in text


def test_tool_token_estimate_includes_delivered_envelope():
    message = "redacted " * 40
    item = systems.ContextItem("a", "fact", "short", 2, 1)
    bundle = systems.ContextBundle("search_memory_tool", (item,), None, False, False, 0, message)
    assert bundle.tokens == systems.estimate_tokens(message)
    assert replace(bundle, delivered=None).tokens == 2
