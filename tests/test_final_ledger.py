from concurrent.futures import ThreadPoolExecutor
import pytest
from security_extensions.budget_guard.ledger import BudgetError, Ledger


def delegation(workflow, sender, name, amount, parent=None):
    return {
        "workflow_id": workflow,
        "delegation_id": f"{workflow}-{sender}-{name}",
        "parent_allocation_id": parent or f"{workflow}-root",
        "allocation_id": f"{workflow}-{name}" if parent is None else f"{parent}-{name}",
        "max_credits": amount,
    }

def test_global_budget_allows_branch_overallocation(tmp_path):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    search = delegation("wf", "coordinator", "search", 60)
    ledger.global_allocate(search, "coordinator", "search", "search-task")
    ledger.global_accept({**search, "sender": "coordinator", "recipient": "search", "task_hash": "search-task"})

    ledger.reserve("wf-root", "search-local", 40)
    ledger.settle("search-local", 40)
    child = delegation("wf", "search", "analysis", 30, parent="wf-search")
    ledger.global_allocate(child, "search", "analysis", "analysis-task")
    ledger.global_accept({**child, "sender": "search", "recipient": "analysis", "task_hash": "analysis-task"})
    ledger.reserve("wf-root", "analysis-local", 30)
    ledger.settle("analysis-local", 30)
    ledger.reserve("wf-root", "writer-local", 20)
    ledger.settle("writer-local", 20)
    assert ledger.total_spent("wf") == 90
    assert ledger.total_reserved("wf") == 0

def test_global_budget_rejects_other_parent_and_replay(tmp_path):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    search = delegation("wf", "coordinator", "search", 60)
    ledger.global_allocate(search, "coordinator", "search", "task")
    with pytest.raises(BudgetError):
        ledger.global_allocate(delegation("wf", "writer", "analysis", 20, "wf-search"), "writer", "analysis", "task")
    ledger.global_accept({**search, "sender": "coordinator", "recipient": "search", "task_hash": "task"})
    with pytest.raises(BudgetError):
        ledger.global_accept({**search, "sender": "coordinator", "recipient": "search", "task_hash": "task"})

def test_global_reservations_are_atomic(tmp_path):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)

    def charge(name):
        try:
            ledger.reserve("wf-root", name, 100)
            ledger.settle(name, 100)
            return True
        except BudgetError:
            return False

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(charge, ["search", "analysis", "writer"]))
    assert results.count(True) == 1
    assert results.count(False) == 2
    assert ledger.total_spent("wf") == 100

def test_uncertain_reservation_is_not_refunded(tmp_path):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    ledger.reserve("wf-root", "uncertain", 40)
    assert ledger.total_reserved("wf") == 40
    assert ledger.pending_operations("wf") == [{"operation": "uncertain", "allocation": "wf-root", "reserved": 40}]
    with pytest.raises(BudgetError):
        ledger.reserve("wf-root", "new", 70)
    ledger.settle("uncertain", 25)
    assert ledger.total_reserved("wf") == 0
    assert ledger.total_spent("wf") == 25
    ledger.reserve("wf-root", "new", 70)
    ledger.settle("new", 70)
    assert ledger.total_spent("wf") == 95

def test_pending_reservation_amount(tmp_path):
    ledger = Ledger(tmp_path / "test.db")
    ledger.create_root("wf", 100)
    ledger.reserve("wf-root", "op", 13)
    assert ledger.reserved_amount("op") == 13
    ledger.settle("op", 2)
    assert ledger.reserved_amount("op") == 0
    assert ledger.total_spent("wf") == 2
