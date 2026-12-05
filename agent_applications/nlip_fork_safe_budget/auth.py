import hashlib
import hmac
import json
import sqlite3
import time
from pathlib import Path
from contextlib import closing
from uuid import uuid4
from nlip_sdk.nlip import NLIPSubMessage
from security_extensions.budget_guard.metadata import MetadataError, matches_label, structured_part, transport_token

SECRET_FILE = Path(__file__).resolve().parents[2] / ".auth_secret"
FIELDS = {"user_id", "request_id", "timestamp", "request_hash", "signature"}


class AuthError(Exception):
    pass


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()

def request_hash(message):
    data = message.to_dict()
    data["submessages"] = [part for part in data.get("submessages", []) if not matches_label(part.get("label"), "user-auth") and not transport_token(part)]
    return hashlib.sha256(encode(data)).hexdigest()

def signature(data, secret_file):
    secret = Path(secret_file).read_bytes().strip()
    if not secret:
        raise AuthError("Empty authentication signing secret")
    return hmac.new(secret, encode(data), hashlib.sha256).hexdigest()

def sign_request(message, user_id, secret_file=SECRET_FILE, timestamp=None, request_id=None):
    if not isinstance(user_id, str) or not user_id:
        raise AuthError("Missing user identity")
    if message.find_labeled_submessage("user-auth") is not None:
        raise AuthError("Request is already signed")

    data = {
        "user_id": user_id,
        "request_id": request_id or uuid4().hex,
        "timestamp": int(time.time()) if timestamp is None else timestamp,
        "request_hash": request_hash(message),
    }
    data["signature"] = signature(data, secret_file)
    message.add_submessage(NLIPSubMessage(format="structured", subformat="json", label="user-auth", content=data,))
    return message


class AuthStore:
    def __init__(self, ledger):
        self.ledger = ledger
        with closing(sqlite3.connect(ledger.path, timeout=10)) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS authenticated_requests (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    timestamp INTEGER NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS workflow_users (
                    workflow TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL
                )
            """)
            db.commit()

    def claim_request(self, data):
        try:
            with self.ledger.transaction() as db:
                db.execute("INSERT INTO authenticated_requests (id, user_id, timestamp) VALUES (?, ?, ?)", (data["request_id"], data["user_id"], data["timestamp"]),)
        except sqlite3.IntegrityError:
            raise AuthError("Authentication request already used") from None

    def record_workflow(self, workflow, user_id):
        with self.ledger.transaction() as db:
            db.execute("INSERT INTO workflow_users (workflow, user_id) VALUES (?, ?)", (workflow, user_id),)


def verify_request(message, store, secret_file=SECRET_FILE, now=None):
    try:
        data = structured_part(message, "user-auth").content
        structured_part(message, "budget-request")
    except MetadataError as error:
        raise AuthError(str(error)) from error

    if not isinstance(data, dict) or set(data) != FIELDS:
        raise AuthError("Invalid authentication fields")
    if not isinstance(data["user_id"], str) or not data["user_id"]:
        raise AuthError("Invalid user identity")
    if not isinstance(data["request_id"], str) or not data["request_id"]:
        raise AuthError("Invalid request ID")
    if type(data["timestamp"]) is not int:
        raise AuthError("Invalid timestamp")
    if (not isinstance(data["request_hash"], str) or not isinstance(data["signature"], str) or
            not data["signature"].isascii()):
        raise AuthError("Invalid authentication signature")

    current = int(time.time()) if now is None else now
    if data["timestamp"] < current - 300 or data["timestamp"] > current + 30:
        raise AuthError("Authentication request expired")
    if data["request_hash"] != request_hash(message):
        raise AuthError("Request was modified after authentication")

    unsigned = {key: value for key, value in data.items() if key != "signature"}
    if not hmac.compare_digest(signature(unsigned, secret_file), data["signature"]):
        raise AuthError("Invalid authentication signature")

    store.claim_request(data)
    return data["user_id"]
