import hashlib
import hmac
import json
import sqlite3
from pathlib import Path
from nlip_sdk.nlip_security_extensions import EnforcementPoint, SecurityDecision, SecurityExtension
from .ledger import BudgetError, Ledger, DB_PATH

SECRET_FILE = Path(__file__).resolve().parents[2] / ".budget_secret"
WORKERS = {"search", "analysis", "writer"}
FIELDS = {"workflow_id", "delegation_id", "parent_allocation_id", "allocation_id", "max_credits"}


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()

def task_hash(message):
    data = message.to_dict()
    data["submessages"] = [
        part for part in data.get("submessages", [])
        if part.get("label") != "budget-delegation" and part.get("format") != "token"
    ]
    return hashlib.sha256(encode(data)).hexdigest()


class BudgetExtension(SecurityExtension):
    def __init__(self, db_path=None, secret_file=None, policy="delegation"):
        self.ledger = Ledger(db_path or DB_PATH)
        self.secret = Path(secret_file or SECRET_FILE).read_bytes().strip()
        if policy not in ("delegation", "global"):
            raise ValueError("Unknown budget policy")
        self.policy = policy

    def signature(self, data):
        return hmac.new(self.secret, encode(data), hashlib.sha256).hexdigest()

    async def evaluate(self, event):
        outgoing = event.point == EnforcementPoint.EGRESS and event.component == "client"
        incoming = event.point == EnforcementPoint.INGRESS and event.component == "server"
        if not ((outgoing and event.peer in WORKERS) or
                (incoming and event.local_entity in WORKERS)):
            return SecurityDecision.allow()

        parts = [
            part for part in (event.message.submessages or [])
            if part.label == "budget-delegation"
        ]
        if len(parts) != 1 or parts[0].format.value != "structured" or parts[0].subformat != "json":
            return SecurityDecision.block("Missing budget delegation")

        data = parts[0].content
        if not isinstance(data, dict):
            return SecurityDecision.block("Invalid budget metadata")

        try:
            if outgoing:
                if set(data) != FIELDS:
                    raise BudgetError("Invalid outgoing budget fields")
                digest = task_hash(event.message)
                if self.policy == "global":
                    self.ledger.global_allocate(data, event.local_entity, event.peer, digest)
                else:
                    self.ledger.allocate(data, event.local_entity, event.peer, digest)
                signed = {
                    **data, "sender": event.local_entity,
                    "recipient": event.peer, "task_hash": digest,
                }
                signed["signature"] = self.signature(signed)
                message = event.message.model_copy(deep=True)
                message.find_labeled_submessage("budget-delegation").content = signed
                return SecurityDecision.replace(message)

            if set(data) != FIELDS | {"sender", "recipient", "task_hash", "signature"}:
                raise BudgetError("Invalid incoming budget fields")
            unsigned = {k: v for k, v in data.items() if k != "signature"}
            if not hmac.compare_digest(self.signature(unsigned), data["signature"]):
                raise BudgetError("Invalid budget signature")
            if data["recipient"] != event.local_entity or data["task_hash"] != task_hash(event.message):
                raise BudgetError("Incorrect recipient or task")
            if self.policy == "global":
                self.ledger.global_accept(data)
            else:
                self.ledger.accept(data)
            return SecurityDecision.allow()
        except (BudgetError, sqlite3.Error, KeyError, TypeError, ValueError) as error:
            return SecurityDecision.block(str(error))
