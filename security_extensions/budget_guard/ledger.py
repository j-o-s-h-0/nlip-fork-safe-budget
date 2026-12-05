import sqlite3
import json
from contextlib import closing, contextmanager
from pathlib import Path

DB_PATH = Path(__file__).resolve().parents[2] / "budget.sqlite3"


class BudgetError(Exception):
    pass

class Ledger:
    def __init__(self, path=DB_PATH):
        self.path = str(path)
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS allocations (
                    id TEXT PRIMARY KEY,
                    workflow TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    parent TEXT,
                    total INTEGER NOT NULL,
                    available INTEGER NOT NULL,
                    reserved INTEGER NOT NULL DEFAULT 0,
                    spent INTEGER NOT NULL DEFAULT 0,
                    delegated INTEGER NOT NULL DEFAULT 0,
                    CHECK (total = available + reserved + spent + delegated),
                    CHECK (available >= 0 AND reserved >= 0 AND spent >= 0 AND delegated >= 0)
                );
                CREATE TABLE IF NOT EXISTS delegations (
                    id TEXT PRIMARY KEY,
                    parent TEXT NOT NULL,
                    child TEXT NOT NULL UNIQUE,
                    sender TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    amount INTEGER NOT NULL,
                    task_hash TEXT NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY,
                    allocation TEXT NOT NULL,
                    maximum INTEGER NOT NULL,
                    actual INTEGER,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS billing_discrepancies (
                    operation TEXT PRIMARY KEY,
                    usage TEXT NOT NULL,
                    reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS global_delegations (
                    id TEXT PRIMARY KEY,
                    workflow TEXT NOT NULL,
                    parent TEXT NOT NULL,
                    child TEXT NOT NULL UNIQUE,
                    sender TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    amount INTEGER NOT NULL,
                    task_hash TEXT NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0
                );
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise

    def create_root(self, workflow, amount):
        if type(amount) is not int or amount <= 0:
            raise BudgetError("Invalid root budget")
        root = f"{workflow}-root"
        with self.transaction() as db:
            db.execute(
                "INSERT INTO allocations (id, workflow, agent, total, available) VALUES (?, ?, 'coordinator', ?, ?)", (root, workflow, amount, amount),
            )
        return root

    def allocate(self, data, sender, recipient, task_hash):
        amount = data["max_credits"]
        if type(amount) is not int or amount <= 0:
            raise BudgetError("Invalid allocation amount")

        delegation = data["delegation_id"]
        parent = data["parent_allocation_id"]
        child = data["allocation_id"]
        workflow = data["workflow_id"]

        with self.transaction() as db:
            previous = db.execute(
                "SELECT parent, child, sender, recipient, amount, task_hash FROM delegations WHERE id=?", (delegation,),
            ).fetchone()
            expected = (parent, child, sender, recipient, amount, task_hash)
            if previous:
                if previous != expected:
                    raise BudgetError("Delegation ID reused with different values")
                return

            owner = db.execute(
                "SELECT workflow, agent FROM allocations WHERE id=?", (parent,)
            ).fetchone()
            if owner != (workflow, sender):
                raise BudgetError("Invalid parent allocation")

            changed = db.execute(
                "UPDATE allocations SET available=available-?, delegated=delegated+? WHERE id=? AND available>=?", (amount, amount, parent, amount),
            ).rowcount
            if changed == 0:
                raise BudgetError("Not enough available credits")

            db.execute(
                "INSERT INTO allocations (id, workflow, agent, parent, total, available) VALUES (?, ?, ?, ?, ?, ?)", (child, workflow, recipient, parent, amount, amount),
            )
            db.execute(
                "INSERT INTO delegations (id, parent, child, sender, recipient, amount, task_hash) VALUES (?, ?, ?, ?, ?, ?, ?)", (delegation, parent, child, sender, recipient, amount, task_hash),
            )

    def accept(self, data):
        with self.transaction() as db:
            row = db.execute(
                "SELECT d.parent, d.child, d.sender, d.recipient, d.amount, d.task_hash, a.workflow FROM delegations d JOIN allocations a ON a.id=d.child WHERE d.id=?", (data["delegation_id"],),
            ).fetchone()
            expected = (
                data["parent_allocation_id"], data["allocation_id"],
                data["sender"], data["recipient"], data["max_credits"],
                data["task_hash"], data["workflow_id"],
            )
            if row != expected:
                raise BudgetError("Unknown or modified delegation")

            changed = db.execute(
                "UPDATE delegations SET delivered=1 WHERE id=? AND delivered=0", (data["delegation_id"],),
            ).rowcount
            if changed == 0:
                raise BudgetError("Delegation already delivered")

    def reserve(self, allocation, operation, amount):
        if type(amount) is not int or amount <= 0:
            raise BudgetError("Invalid reservation")
        with self.transaction() as db:
            if db.execute("SELECT id FROM operations WHERE id=?", (operation,)).fetchone():
                raise BudgetError("Operation already reserved")
            changed = db.execute(
                "UPDATE allocations SET available=available-?, reserved=reserved+? WHERE id=? AND available>=?", (amount, amount, allocation, amount),
            ).rowcount
            if changed == 0:
                raise BudgetError("Not enough credits to execute")
            db.execute(
                "INSERT INTO operations (id, allocation, maximum, status) VALUES (?, ?, ?, 'reserved')", (operation, allocation, amount),
            )

    def settle(self, operation, actual):
        if type(actual) is not int or actual < 0:
            raise BudgetError("Invalid actual cost")
        with self.transaction() as db:
            row = db.execute(
                "SELECT allocation, maximum, status FROM operations WHERE id=?", (operation,)
            ).fetchone()
            if not row or row[2] != "reserved" or actual > row[1]:
                raise BudgetError("Invalid settlement")
            allocation, maximum, _ = row
            db.execute(
                "UPDATE allocations SET reserved=reserved-?, spent=spent+?, available=available+? WHERE id=?", (maximum, actual, maximum - actual, allocation),
            )
            db.execute(
                "UPDATE operations SET actual=?, status='settled' WHERE id=?", (actual, operation)
            )

    def total_spent(self, workflow):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT COALESCE(SUM(spent), 0) FROM allocations WHERE workflow=?", (workflow,),
            ).fetchone()[0]

    def global_allocate(self, data, sender, recipient, digest):
        amount = data["max_credits"]
        if type(amount) is not int or amount <= 0:
            raise BudgetError("Invalid allocation amount")
        workflow = data["workflow_id"]
        parent = data["parent_allocation_id"]
        child = data["allocation_id"]
        delegation = data["delegation_id"]

        with self.transaction() as db:
            previous = db.execute(
                "SELECT workflow, parent, child, sender, recipient, amount, task_hash FROM global_delegations WHERE id=?", (delegation,),
            ).fetchone()
            expected = (workflow, parent, child, sender, recipient, amount, digest)
            if previous:
                if previous != expected:
                    raise BudgetError("Delegation ID reused with different values")
                return

            root = db.execute(
                "SELECT agent FROM allocations WHERE id=? AND workflow=?", (parent, workflow),
            ).fetchone()
            owner = db.execute(
                "SELECT recipient FROM global_delegations WHERE child=? AND workflow=? AND delivered=1", (parent, workflow),
            ).fetchone()
            if (root and root[0] != sender) or (not root and owner != (sender,)):
                raise BudgetError("Invalid global delegation parent")
            db.execute(
                "INSERT INTO global_delegations (id, workflow, parent, child, sender, recipient, amount, task_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (delegation, workflow, parent, child, sender, recipient, amount, digest),
            )

    def global_accept(self, data):
        with self.transaction() as db:
            row = db.execute(
                "SELECT workflow, parent, child, sender, recipient, amount, task_hash FROM global_delegations WHERE id=?", (data["delegation_id"],),
            ).fetchone()
            expected = (
                data["workflow_id"], data["parent_allocation_id"], data["allocation_id"],
                data["sender"], data["recipient"], data["max_credits"], data["task_hash"],
            )
            if row != expected:
                raise BudgetError("Unknown or modified global delegation")
            changed = db.execute(
                "UPDATE global_delegations SET delivered=1 WHERE id=? AND delivered=0", (data["delegation_id"],),
            ).rowcount
            if changed == 0:
                raise BudgetError("Global delegation already delivered")

    def total_reserved(self, workflow):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT COALESCE(SUM(reserved), 0) FROM allocations WHERE workflow=?", (workflow,),
            ).fetchone()[0]

    def pending_operations(self, workflow=None):
        with closing(sqlite3.connect(self.path)) as db:
            if workflow is None:
                rows = db.execute(
                    "SELECT o.id, o.allocation, o.maximum FROM operations o WHERE o.status='reserved' ORDER BY o.id"
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT o.id, o.allocation, o.maximum FROM operations o JOIN allocations a ON a.id=o.allocation WHERE o.status='reserved' AND a.workflow=? ORDER BY o.id", (workflow,),
                ).fetchall()
        return [{"operation": row[0], "allocation": row[1], "reserved": row[2]} for row in rows]

    def reserved_amount(self, operation):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT maximum FROM operations WHERE id=? AND status='reserved'", (operation,),
            ).fetchone()
            return row[0] if row else 0

    def delegation_delivered(self, delegation, policy):
        table = "global_delegations" if policy == "global" else "delegations"
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            row = db.execute(f"SELECT delivered FROM {table} WHERE id=?", (delegation,)).fetchone()
            return bool(row and row[0])

    def record_billing_discrepancy(self, operation, usage, reason):
        with self.transaction() as db:
            db.execute("INSERT INTO billing_discrepancies (operation, usage, reason) VALUES (?, ?, ?)", (operation, json.dumps(usage), reason))

    def billing_discrepancies(self, workflow=None):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            query = "SELECT b.operation, b.usage, b.reason FROM billing_discrepancies b JOIN operations o ON o.id=b.operation JOIN allocations a ON a.id=o.allocation"
            if workflow is None:
                rows = db.execute(query + " ORDER BY b.operation").fetchall()
            else:
                rows = db.execute(query + " WHERE a.workflow=? ORDER BY b.operation", (workflow,)).fetchall()
        return [{"operation": row[0], "usage": json.loads(row[1]), "reason": row[2]} for row in rows]
