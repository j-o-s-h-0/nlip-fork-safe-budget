import asyncio
from types import SimpleNamespace
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_security_extensions import SecurityExtensionManager
from agent_applications.nlip_fork_safe_budget import agents
from security_extensions.budget_guard.ledger import Ledger


class FakeClient:
    def __init__(self):
        self.calls = []

    async def send(self, name, message, scope=None):
        part = message.find_labeled_submessage("research-context")
        self.calls.append((name, part.content if part else None))
        return SimpleNamespace(content={
            "agent": name,
            "result": f"{name.upper()} ANSWER",
            "total_charged_credits": {"search": 8, "analysis": 6, "writer": 5}[name],
        })


def test_real_provider_passes_results_between_agents(tmp_path, monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(agents.NLIPClient, "from_config", lambda *args, **kwargs: client)
    monkeypatch.setattr(agents, "Ledger", lambda: Ledger(tmp_path / "test.db"))
    config = {"demo": {"require_auth": False, "budget_policy": "off", "provider": "openai"}}
    coordinator = agents.Coordinator(config, SecurityExtensionManager("coordinator"), False)

    message = NLIPMessage.text("Research a topic")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="budget-request",
        content={"credits": 100, "mode": "normal"},
    ))
    response = asyncio.run(coordinator.handle(message, SimpleNamespace(id="test-session"))).content
    assert [name for name, _ in client.calls] == ["search", "analysis", "writer"]
    assert client.calls[1][1] == {"search": "SEARCH ANSWER"}
    assert client.calls[2][1] == {"search": "SEARCH ANSWER", "analysis": "ANALYSIS ANSWER"}
    assert response["final_answer"] == "WRITER ANSWER"
    assert response["total_credits_used"] == 19

def test_real_provider_stops_after_search_error(tmp_path, monkeypatch):
    client = FakeClient()

    async def failed_search(name, message, scope=None):
        client.calls.append((name, None))
        return SimpleNamespace(content={"agent": name, "error": "Could not count input tokens"})

    client.send = failed_search
    monkeypatch.setattr(agents.NLIPClient, "from_config", lambda *args, **kwargs: client)
    monkeypatch.setattr(agents, "Ledger", lambda: Ledger(tmp_path / "test.db"))
    config = {"demo": {"require_auth": False, "budget_policy": "off", "provider": "openai"}}
    coordinator = agents.Coordinator(config, SecurityExtensionManager("coordinator"), False)
    message = NLIPMessage.text("Research a topic")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="budget-request",
        content={"credits": 100, "mode": "normal"},
    ))
    response = asyncio.run(coordinator.handle(message, SimpleNamespace(id="test-session"))).content
    assert [name for name, _ in client.calls] == ["search"]
    assert response["final_answer"] is None
    assert response["api_usage_incomplete"] is True

def test_real_provider_stops_after_analysis_error(tmp_path, monkeypatch):
    client = FakeClient()
    original_send = client.send

    async def failed_analysis(name, message, scope=None):
        if name == "analysis":
            client.calls.append((name, None))
            return SimpleNamespace(content={"agent": name, "error": "OpenAI request failed"})
        return await original_send(name, message, scope=scope)

    client.send = failed_analysis
    monkeypatch.setattr(agents.NLIPClient, "from_config", lambda *args, **kwargs: client)
    monkeypatch.setattr(agents, "Ledger", lambda: Ledger(tmp_path / "test.db"))
    config = {"demo": {"require_auth": False, "budget_policy": "off", "provider": "openai"}}
    coordinator = agents.Coordinator(config, SecurityExtensionManager("coordinator"), False)
    message = NLIPMessage.text("Research a topic")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="budget-request",
        content={"credits": 100, "mode": "normal"},
    ))
    response = asyncio.run(coordinator.handle(message, SimpleNamespace(id="test-session"))).content
    assert [name for name, _ in client.calls] == ["search", "analysis"]
    assert response["final_answer"] is None
