import asyncio
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_security_extensions import EnforcementPoint, SecurityAction, SecurityEvent
from security_extensions.budget_guard.extension import BudgetExtension


class Session:
    id = "test-session"
    peer = "search"


def delegation(workflow, parent, child, amount, delegation_id):
    message = NLIPMessage.text(f"Task for {child}")
    message.add_submessage(NLIPSubMessage(
        format="structured", subformat="json", label="budget-delegation",
        content={
            "workflow_id": workflow,
            "delegation_id": delegation_id,
            "parent_allocation_id": parent,
            "allocation_id": f"{workflow}-{child}" if parent == f"{workflow}-root" else f"{parent}-{child}",
            "max_credits": amount,
        },
    ))
    return message

def evaluate(guard, message, point, sender, recipient, component):
    event = SecurityEvent(
        point=point, message=message, session=Session(),
        local_entity=sender, peer=recipient, component=component,
    )
    return asyncio.run(guard.evaluate(event))

def test_global_extension_signs_nested_delegation(tmp_path):
    key = tmp_path / "secret"
    key.write_text("test-secret")
    guard = BudgetExtension(tmp_path / "global.db", key, policy="global")
    guard.ledger.create_root("wf", 100)

    first = delegation("wf", "wf-root", "search", 60, "d1")
    out = evaluate(guard, first, EnforcementPoint.EGRESS, "coordinator", "search", "client")
    assert out.action == SecurityAction.REPLACE
    assert evaluate(guard, out.message, EnforcementPoint.INGRESS, "search", None, "server").action == SecurityAction.ALLOW
    guard.ledger.reserve("wf-root", "search-cost", 40)
    guard.ledger.settle("search-cost", 40)

    child = delegation("wf", "wf-search", "analysis", 30, "d2")
    out = evaluate(guard, child, EnforcementPoint.EGRESS, "search", "analysis", "client")
    assert out.action == SecurityAction.REPLACE
    assert evaluate(guard, out.message, EnforcementPoint.INGRESS, "analysis", None, "server").action == SecurityAction.ALLOW
    guard.ledger.reserve("wf-root", "analysis-cost", 30)
    guard.ledger.settle("analysis-cost", 30)
    assert guard.ledger.total_spent("wf") == 70

    changed = out.message.model_copy(deep=True)
    changed.content = "Different task"
    assert evaluate(guard, changed, EnforcementPoint.INGRESS, "analysis", None, "server").action == SecurityAction.BLOCK
