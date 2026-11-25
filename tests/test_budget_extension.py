import asyncio
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_security_extensions import EnforcementPoint, SecurityAction, SecurityEvent
from security_extensions.budget_guard.extension import BudgetExtension


class Session:
    id = "test-session"
    peer = "search"


def test_signed_delegation(tmp_path):
    key = tmp_path / "secret"
    key.write_text("local-test-secret")
    guard = BudgetExtension(tmp_path / "test.db", key)
    guard.ledger.create_root("wf", 100)

    request = NLIPMessage.text("Search for papers")
    request.add_submessage(NLIPSubMessage(
        format="structured", subformat="json", label="budget-delegation",
        content={
            "workflow_id": "wf", "delegation_id": "d1",
            "parent_allocation_id": "wf-root", "allocation_id": "wf-search",
            "max_credits": 40,
        },
    ))

    outgoing = SecurityEvent(
        point=EnforcementPoint.EGRESS, message=request, session=Session(),
        local_entity="coordinator", peer="search", component="client",
    )
    decision = asyncio.run(guard.evaluate(outgoing))
    assert decision.action == SecurityAction.REPLACE

    incoming = SecurityEvent(
        point=EnforcementPoint.INGRESS, message=decision.message, session=Session(),
        local_entity="search", peer=None, component="server",
    )
    assert asyncio.run(guard.evaluate(incoming)).action == SecurityAction.ALLOW
    assert asyncio.run(guard.evaluate(incoming)).action == SecurityAction.BLOCK

    changed = decision.message.model_copy(deep=True)
    changed.content = "Different task"
    tampered = SecurityEvent(
        point=EnforcementPoint.INGRESS, message=changed, session=Session(),
        local_entity="search", peer=None, component="server",
    )
    assert asyncio.run(guard.evaluate(tampered)).action == SecurityAction.BLOCK
