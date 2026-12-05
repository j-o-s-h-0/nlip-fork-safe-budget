import hashlib
import hmac
import json
import sqlite3
from pathlib import Path
from nlip_sdk.nlip_security_extensions import EnforcementPoint, SecurityDecision, SecurityExtension
from .ledger import BudgetError, Ledger, DB_PATH
from .metadata import matches_label, transport_token, worker_metadata

SECRET_FILE = Path(__file__).resolve().parents[2] / ".budget_secret"
WORKERS = {"search", "analysis", "writer"}


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()

def task_hash(message):
    data = message.to_dict()
    data["submessages"] = [
        part for part in data.get("submessages", [])
        if not matches_label(part.get("label"), "budget-delegation") and not transport_token(part)
    ]
    return hashlib.sha256(encode(data)).hexdigest()


class BudgetExtension(SecurityExtension):
    def __init__(self, db_path=None, secret_file=None, policy="delegation"):
        self.ledger = Ledger(db_path or DB_PATH)
        self.secret = Path(secret_file or SECRET_FILE).read_bytes().strip()
        if not self.secret:
            raise ValueError("Empty budget signing secret")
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

        try:
            part, _, _ = worker_metadata(event.message, signed=incoming)
            data = part.content
            if outgoing:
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
