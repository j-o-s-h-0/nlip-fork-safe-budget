from concurrent.futures import ThreadPoolExecutor
import pytest
from security_extensions.budget_guard.ledger import BudgetError, Ledger


def request(workflow, name, amount):
    return {
        "workflow_id": workflow,
        "delegation_id": f"{workflow}-{name}",
        "parent_allocation_id": f"{workflow}-root",
        "allocation_id": f"{workflow}-{name}",
        "max_credits": amount,
    }

def test_parallel_allocation(tmp_path):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)

    def allocate(name):
        try:
            ledger.allocate(request("wf", name, 80), "coordinator", name, "task")
            return True
        except BudgetError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(allocate, ["search", "writer"]))
    assert results.count(True) == 1
    assert results.count(False) == 1

def test_nested_and_settle(tmp_path):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    ledger.allocate(request("wf", "search", 60), "coordinator", "search", "task")
    child = {
        "workflow_id": "wf", "delegation_id": "sub",
        "parent_allocation_id": "wf-search", "allocation_id": "wf-analysis",
        "max_credits": 20,
    }
    ledger.allocate(child, "search", "analysis", "child-task")
    ledger.reserve("wf-analysis", "op1", 15)
    ledger.settle("op1", 10)
    assert ledger.total_spent("wf") == 10
    with pytest.raises(BudgetError):
        ledger.reserve("wf-analysis", "op1", 15)

def test_duplicate_delegation(tmp_path):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    data = request("wf", "search", 30)
    ledger.allocate(data, "coordinator", "search", "task")
    ledger.allocate(data, "coordinator", "search", "task")
    with pytest.raises(BudgetError):
        ledger.allocate(data, "coordinator", "search", "changed-task")
    assert ledger.accept({**data, "sender": "coordinator", "recipient": "search", "task_hash": "task"}) is None
    with pytest.raises(BudgetError):
        ledger.accept({**data, "sender": "coordinator", "recipient": "search", "task_hash": "task"})
