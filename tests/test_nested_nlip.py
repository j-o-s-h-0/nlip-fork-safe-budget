import asyncio
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_security_extensions import EnforcementPoint, SecurityAction, SecurityEvent
from security_extensions.budget_guard.extension import BudgetExtension


class Session:
    id = "test-session"
    peer = "search"


def delegation(workflow, sender, child, amount, parent=None):
    message = NLIPMessage.text(f"Task for {child}")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="budget-delegation",
        content={
            "workflow_id": workflow,
            "delegation_id": f"{workflow}-{sender}-{child}",
            "parent_allocation_id": parent or f"{workflow}-root",
            "allocation_id": f"{workflow}-{child}" if parent is None else f"{parent}-{child}",
            "max_credits": amount,
        },
    ))
    return message

def check(guard, message, point, component, sender, recipient):
    event = SecurityEvent(point=point, message=message, session=Session(), local_entity=sender, peer=recipient, component=component,)
    return asyncio.run(guard.evaluate(event))

def test_nested_nlip_allocation(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("test-secret")
    guard = BudgetExtension(tmp_path / "test.db", secret)
    guard.ledger.create_root("wf", 100)

    first = delegation("wf", "coordinator", "search", 60)
    outgoing = check(guard, first, EnforcementPoint.EGRESS, "client", "coordinator", "search")
    assert outgoing.action == SecurityAction.REPLACE
    incoming = check(guard, outgoing.message, EnforcementPoint.INGRESS, "server", "search", None)
    assert incoming.action == SecurityAction.ALLOW

    guard.ledger.reserve("wf-search", "search-work", 40)
    guard.ledger.settle("search-work", 40)

    child = delegation("wf", "search", "analysis", 20, parent="wf-search")
    outgoing = check(guard, child, EnforcementPoint.EGRESS, "client", "search", "analysis")
    assert outgoing.action == SecurityAction.REPLACE
    incoming = check(guard, outgoing.message, EnforcementPoint.INGRESS, "server", "analysis", None)
    assert incoming.action == SecurityAction.ALLOW

    guard.ledger.reserve("wf-search-analysis", "analysis-work", 20)
    guard.ledger.settle("analysis-work", 20)
    assert guard.ledger.total_spent("wf") == 60

def test_nested_overallocation_with_global_credits_left(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("test-secret")
    guard = BudgetExtension(tmp_path / "test.db", secret)
    guard.ledger.create_root("wf", 100)

    first = delegation("wf", "coordinator", "search", 60)
    signed = check(guard, first, EnforcementPoint.EGRESS, "client", "coordinator", "search")
    assert signed.action == SecurityAction.REPLACE

    guard.ledger.reserve("wf-search", "search-work", 40)
    guard.ledger.settle("search-work", 40)

    child = delegation("wf", "search", "analysis", 30, parent="wf-search")
    rejected = check(guard, child, EnforcementPoint.EGRESS, "client", "search", "analysis")
    assert rejected.action == SecurityAction.BLOCK
    assert guard.ledger.total_spent("wf") == 40

def test_signed_work_plan_cannot_be_changed(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("test-secret")
    guard = BudgetExtension(tmp_path / "test.db", secret)
    guard.ledger.create_root("wf", 100)

    first = delegation("wf", "coordinator", "search", 60)
    first.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="work-plan",
        content={"local_credits": 40, "child_credits": 20},
    ))
    signed = check(guard, first, EnforcementPoint.EGRESS, "client", "coordinator", "search")
    assert signed.action == SecurityAction.REPLACE

    changed = signed.message.model_copy(deep=True)
    changed.find_labeled_submessage("work-plan").content["child_credits"] = 30
    rejected = check(guard, changed, EnforcementPoint.INGRESS, "server", "search", None)
    assert rejected.action == SecurityAction.BLOCK

def test_worker_cannot_delegate_another_agents_credits(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("test-secret")
    guard = BudgetExtension(tmp_path / "test.db", secret)
    guard.ledger.create_root("wf", 100)

    first = delegation("wf", "coordinator", "search", 60)
    signed = check(guard, first, EnforcementPoint.EGRESS, "client", "coordinator", "search")
    assert signed.action == SecurityAction.REPLACE

    child = delegation("wf", "writer", "analysis", 20, parent="wf-search")
    result = check(guard, child, EnforcementPoint.EGRESS, "client", "writer", "analysis")
    assert result.action == SecurityAction.BLOCK
