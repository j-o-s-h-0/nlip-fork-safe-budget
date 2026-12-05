import asyncio
import sys
from types import SimpleNamespace
import pytest
from security_extensions.budget_guard.ledger import BudgetError, Ledger
from security_extensions.budget_guard.llm_hook import UncertainCallError, agent_call, token_cost, usd_to_credits


def fake_openai(monkeypatch, input_count=100, input_used=90, output_used=100, cached=0, error=None, status="completed", output_text="An actual model answer"):
    calls = []

    class Responses:
        def __init__(self):
            self.input_tokens = SimpleNamespace(count=self.count)

        async def count(self, **kwargs):
            calls.append(("count", kwargs))
            return SimpleNamespace(input_tokens=input_count)

        async def create(self, **kwargs):
            calls.append(("create", kwargs))
            if error is not None:
                raise error
            usage = SimpleNamespace(
                input_tokens=input_used, output_tokens=output_used,
                total_tokens=input_used + output_used,
                input_tokens_details=SimpleNamespace(cached_tokens=cached),
            )
            return SimpleNamespace(output_text=output_text, status=status, usage=usage, id="resp_test")

    class FakeClient:
        def __init__(self, **kwargs):
            calls.append(("client", kwargs))
            self.responses = Responses()

        async def close(self):
            pass

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(AsyncOpenAI=FakeClient))
    return calls

def test_simulated_agent_credits(tmp_path):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    output, usage = asyncio.run(agent_call(ledger, "wf-root", "op1", 40, "search", "Test topic"))
    assert "Test topic" in output
    assert usage["total_tokens"] == 0
    assert usage["charged_credits"] == 40
    assert ledger.total_spent("wf") == 40
    assert ledger.total_reserved("wf") == 0

def test_failure_keeps_reserved_credits(tmp_path):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    with pytest.raises(UncertainCallError):
        asyncio.run(agent_call(ledger, "wf-root", "op1", 40, "search", "Test", fail_after_reserve=True))
    assert ledger.total_spent("wf") == 0
    assert ledger.total_reserved("wf") == 40

def test_actual_token_charge_and_refund(tmp_path, monkeypatch):
    calls = fake_openai(monkeypatch)
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    output, usage = asyncio.run(agent_call(
        ledger, "wf-root", "op1", 40, "analysis", "Analyze this", provider="openai",
    ))
    assert output == "An actual model answer"
    assert usage["total_tokens"] == 190
    assert usage["estimated_usd"] == float(token_cost(90, 100))
    assert usage["charged_credits"] == usd_to_credits(token_cost(90, 100), "0.00025")
    assert usage["reserved_credits"] > usage["charged_credits"]
    assert ledger.total_spent("wf") == usage["charged_credits"]
    assert ledger.total_reserved("wf") == 0
    assert calls[1][0] == "count" and calls[2][0] == "create"
    assert calls[2][1]["input"] == "Analyze this"
    assert calls[2][1]["max_output_tokens"] == 650
    assert calls[2][1]["store"] is False
    assert calls[2][1]["service_tier"] == "default"
    assert calls[0][1]["max_retries"] == 0

def test_cached_usage_is_cheaper(tmp_path, monkeypatch):
    fake_openai(monkeypatch, input_count=1000, input_used=900, output_used=50, cached=800)
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    _, usage = asyncio.run(agent_call(ledger, "wf-root", "op", 40, "writer", "Write", provider="openai"))
    assert usage["estimated_usd"] == float(token_cost(900, 50, cached_tokens=800))
    assert ledger.total_spent("wf") == usage["charged_credits"]

def test_budget_blocks_before_generation(tmp_path, monkeypatch):
    calls = fake_openai(monkeypatch, input_count=1000)
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 2)
    with pytest.raises(BudgetError):
        asyncio.run(agent_call(ledger, "wf-root", "op1", 2, "search", "Research", provider="openai"))
    assert not any(kind == "create" for kind, _ in calls)
    assert ledger.total_spent("wf") == 0
    assert ledger.total_reserved("wf") == 0

def test_openai_error_holds_reservation(tmp_path, monkeypatch):
    fake_openai(monkeypatch, error=RuntimeError("Connection lost after request was sent"))
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    with pytest.raises(UncertainCallError):
        asyncio.run(agent_call(ledger, "wf-root", "op1", 40, "search", "Test", provider="openai"))
    assert ledger.total_spent("wf") == 0
    assert ledger.total_reserved("wf") > 0

def test_actual_usage_exceeds_count_is_not_refunded(tmp_path, monkeypatch):
    fake_openai(monkeypatch, input_count=100, input_used=200, output_used=100)
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    with pytest.raises(UncertainCallError) as error:
        asyncio.run(agent_call(ledger, "wf-root", "op1", 40, "search", "Test", provider="openai"))
    assert ledger.total_spent("wf") == 0
    assert ledger.total_reserved("wf") > 0
    assert error.value.usage["response_id"] == "resp_test"
    assert error.value.usage["input_tokens"] == 200
    records = ledger.billing_discrepancies("wf")
    assert len(records) == 1
    assert records[0]["usage"] == error.value.usage

def test_credit_rounding_and_unknown_prices():
    assert usd_to_credits("0.00026", "0.00025") == 2
    assert usd_to_credits("0.00025", "0.00025") == 1
    with pytest.raises(ValueError):
        token_cost(1, 2, model="unpriced-model")
    with pytest.raises(ValueError):
        usd_to_credits("1", "0")

def test_incomplete_or_empty_response_still_settles(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    fake_openai(monkeypatch, status="incomplete")
    _, usage = asyncio.run(agent_call(ledger, "wf-root", "op1", 40, "search", "Test", provider="openai"))
    assert usage["error"] == "OpenAI response status: incomplete"
    assert ledger.total_spent("wf") == usage["charged_credits"]
    assert ledger.total_reserved("wf") == 0

    fake_openai(monkeypatch, output_text="")
    _, usage = asyncio.run(agent_call(ledger, "wf-root", "op2", 40, "search", "Test", provider="openai"))
    assert usage["error"] == "OpenAI returned no text"
    assert ledger.total_reserved("wf") == 0
