import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import pytest
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_security_extensions import EnforcementPoint, SecurityAction, SecurityEvent, SecurityExtensionManager
from security_extensions.budget_guard.extension import BudgetExtension
from security_extensions.budget_guard.ledger import BudgetError, Ledger
from agent_applications.nlip_fork_safe_budget.auth import AuthError, AuthStore, sign_request, verify_request
from agent_applications.nlip_fork_safe_budget import agents


def delegation():
    message = NLIPMessage.text("Research a topic")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="budget-delegation",
        content={"workflow_id": "wf", "delegation_id": "d1", "parent_allocation_id": "wf-root", "allocation_id": "wf-search", "max_credits": 40},
    ))
    return message

def check(guard, message, incoming=False, recipient="search"):
    return asyncio.run(guard.evaluate(SecurityEvent(
        point=EnforcementPoint.INGRESS if incoming else EnforcementPoint.EGRESS,
        message=message, session=SimpleNamespace(id="session", peer="search"),
        local_entity=recipient if incoming else "coordinator",
        peer=None if incoming else "search", component="server" if incoming else "client",
    )))

@pytest.fixture
def guard(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("test-secret")
    guard = BudgetExtension(tmp_path / "test.db", secret)
    guard.ledger.create_root("wf", 100)
    return guard

def test_case_insensitive_label_and_conversation_token(guard):
    request = delegation()
    request.submessages[0].label = "BUDGET-DELEGATION"
    signed = check(guard, request)
    assert signed.action == SecurityAction.REPLACE
    signed.message.add_token("session-id", "conversation_search")
    assert check(guard, signed.message, incoming=True).action == SecurityAction.ALLOW

def test_duplicate_delegation_labels(guard):
    request = delegation()
    duplicate = request.submessages[0].model_copy(deep=True)
    duplicate.label = "BUDGET-DELEGATION"
    request.submessages.insert(0, duplicate)
    assert check(guard, request).action == SecurityAction.BLOCK

@pytest.mark.parametrize("label", ["BUDGET-DELEGATION", "WORK-PLAN", "RESEARCH-CONTEXT"])
def test_unsigned_metadata_token(guard, label):
    signed = check(guard, delegation()).message
    signed.submessages.insert(0, NLIPSubMessage(
        format="token",
        subformat="conversation_search",
        label=label,
        content={"local_credits": 10},
    ))
    assert check(guard, signed, incoming=True).action == SecurityAction.BLOCK
    assert not guard.ledger.delegation_delivered("d1", "delegation")

def test_duplicate_and_malformed_work_plan(guard):
    request = delegation()
    plan = NLIPSubMessage(
        format="structured",
        subformat="json",
        label="work-plan",
        content={"local_credits": 10}
    )
    request.add_submessage(plan)
    duplicate = plan.model_copy(deep=True)
    duplicate.label = "WORK-PLAN"
    request.add_submessage(duplicate)
    assert check(guard, request).action == SecurityAction.BLOCK
    request.submessages.pop()
    plan.content = {"local_credits": True}
    request.submessages[-1].content = {"local_credits": True}
    assert check(guard, request).action == SecurityAction.BLOCK

def test_wrong_recipient_and_unsigned_message(guard):
    assert check(guard, delegation(), incoming=True).action == SecurityAction.BLOCK
    signed = check(guard, delegation()).message
    assert check(guard, signed, incoming=True, recipient="writer").action == SecurityAction.BLOCK
    assert check(guard, signed, incoming=True).action == SecurityAction.ALLOW

def test_authentication_rejects_ambiguous_budget(tmp_path):
    secret = tmp_path / "auth-secret"
    secret.write_text("auth-test")
    store = AuthStore(Ledger(tmp_path / "auth.db"))
    message = NLIPMessage.text("Research a topic")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="budget-request",
        content={"credits": 100, "mode": "normal"}
    ))
    sign_request(message, "user", secret, timestamp=1000)
    message.submessages.insert(0, NLIPSubMessage(
        format="token",
        subformat="conversation_user",
        label="BUDGET-REQUEST",
        content={"credits": 100, "mode": "attack"}
    ))
    with pytest.raises(AuthError):
        verify_request(message, store, secret, now=1000)

def test_worker_handles_malformed_request_without_defense(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "Ledger", lambda: Ledger(tmp_path / "test.db"))
    worker = agents.Worker("analysis", SecurityExtensionManager("analysis"), False, {"demo": {"provider": "simulated", "budget_policy": "off"}})
    result = asyncio.run(worker.handle(NLIPMessage.text("missing delegation"), SimpleNamespace(id="test")))
    assert result.content["error"]
    assert result.content["delegation_accepted"] is False

def test_parallel_reservations_inside_branch(guard):
    signed = check(guard, delegation()).message
    assert check(guard, signed, incoming=True).action == SecurityAction.ALLOW

    def reserve(name):
        try:
            guard.ledger.reserve("wf-search", name, 30)
            return True
        except BudgetError:
            return False

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(reserve, ["first", "second", "third"]))
    assert results.count(True) == 1
    assert guard.ledger.total_reserved("wf") == 30
    operation = guard.ledger.pending_operations("wf")[0]["operation"]
    with pytest.raises(BudgetError):
        guard.ledger.settle(operation, 31)
    guard.ledger.settle(operation, 25)
    assert guard.ledger.total_spent("wf") == 25
    assert guard.ledger.total_reserved("wf") == 0

def test_accepted_nested_delegation_followed_by_failure(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path / "test.db")
    monkeypatch.setattr(agents, "Ledger", lambda: ledger)

    class FakeClient:
        async def send(self, name, message, scope=None):
            data = message.find_labeled_submessage("budget-delegation").content
            workflow = data["workflow_id"]
            ledger.global_allocate(data, "coordinator", name, "task")
            ledger.global_accept({**data, "sender": "coordinator", "recipient": name, "task_hash": "task"})
            child = {"workflow_id": workflow, "delegation_id": f"{workflow}-search-analysis",
                     "parent_allocation_id": data["allocation_id"], "allocation_id": f"{workflow}-search-analysis", "max_credits": 65}
            ledger.global_allocate(child, "search", "analysis", "child")
            ledger.global_accept({**child, "sender": "search", "recipient": "analysis", "task_hash": "child"})
            return SimpleNamespace(content={"agent": "search", "result": "Research", "charged_credits": 6,
                "nested_requested_credits": 65, "nested_result": {"agent": "analysis", "error": "API failure"}})

    monkeypatch.setattr(agents.NLIPClient, "from_config", lambda *args, **kwargs: FakeClient())
    coordinator = agents.Coordinator({"demo": {"provider": "openai", "budget_policy": "global"}}, SecurityExtensionManager("coordinator"), True)
    message = NLIPMessage.text("Research a topic")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="budget-request",
        content={"credits": 100, "mode": "nested_attack"}
    ))
    result = asyncio.run(coordinator.handle(message, SimpleNamespace(id="test"))).content
    assert result["nested_delegation_accepted"] is True
    assert result["attempted_overallocation_credits"] == 11
    assert result["accepted_overallocation_credits"] == 11
    assert result["api_usage_incomplete"] is True

def test_duplicate_authentication_labels(tmp_path):
    secret = tmp_path / "auth-secret"
    secret.write_text("auth-test")
    store = AuthStore(Ledger(tmp_path / "auth.db"))
    message = NLIPMessage.text("Research a topic")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="BUDGET-REQUEST",
        content={"credits": 100, "mode": "normal"}
    ))
    sign_request(message, "user", secret, timestamp=1000)
    duplicate = message.find_labeled_submessage("user-auth").model_copy(deep=True)
    duplicate.label = "USER-AUTH"
    message.add_submessage(duplicate)
    with pytest.raises(AuthError):
        verify_request(message, store, secret, now=1000)
    message.submessages.pop()
    message.add_token("session-id", "conversation_user")
    assert verify_request(message, store, secret, now=1000) == "user"
