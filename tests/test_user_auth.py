import sqlite3
import pytest
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from agent_applications.nlip_fork_safe_budget.auth import AuthError, AuthStore, sign_request, verify_request
from security_extensions.budget_guard.ledger import Ledger


def request():
    message = NLIPMessage.text("Research AI and work")
    message.add_submessage(NLIPSubMessage(
        format="structured", subformat="json", label="budget-request",
        content={"credits": 100, "mode": "normal"},
    ))
    return message

def test_signed_user_request(tmp_path):
    key = tmp_path / "auth-secret"
    key.write_text("example-test-secret")
    ledger = Ledger(tmp_path / "test.db")
    store = AuthStore(ledger)
    message = sign_request(request(), "google-user-1", key, timestamp=1000, request_id="r1")

    assert verify_request(message, store, key, now=1000) == "google-user-1"
    with pytest.raises(AuthError):
        verify_request(message, store, key, now=1000)

    ledger.create_root("wf", 100)
    store.record_workflow("wf", "google-user-1")
    with sqlite3.connect(ledger.path) as db:
        assert db.execute("SELECT user_id FROM workflow_users WHERE workflow='wf'").fetchone() == ("google-user-1",)

def test_modified_or_expired_request(tmp_path):
    key = tmp_path / "auth-secret"
    key.write_text("example-test-secret")
    store = AuthStore(Ledger(tmp_path / "test.db"))

    changed = sign_request(request(), "google-user-1", key, timestamp=1000, request_id="r2")
    changed.content = "Different task"
    with pytest.raises(AuthError):
        verify_request(changed, store, key, now=1000)

    expired = sign_request(request(), "google-user-1", key, timestamp=1000, request_id="r3")
    with pytest.raises(AuthError):
        verify_request(expired, store, key, now=1400)

def test_missing_authentication(tmp_path):
    store = AuthStore(Ledger(tmp_path / "test.db"))
    with pytest.raises(AuthError):
        verify_request(request(), store)

def test_conversation_token(tmp_path):
    key = tmp_path / "auth-secret"
    key.write_text("example-test-secret")
    store = AuthStore(Ledger(tmp_path / "test.db"))

    message = sign_request(request(), "google-user-1", key, timestamp=1000, request_id="r4")

    message.add_submessage(NLIPSubMessage(
        format="token", subformat="conversation_user", content="session-id",
    ))

    assert verify_request(message, store, key, now=1000) == "google-user-1"
