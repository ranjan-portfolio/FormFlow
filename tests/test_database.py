"""What both databases must do the same way, and what is special to DynamoDB."""

import threading
from datetime import UTC, datetime, timedelta

import mongomock
import pytest
from conftest import ENDPOINT, everything
from test_formflow import EMAILS, env  # noqa: F401 - used as a fixture

from formflow import database, dynamo
from formflow import store as store_module
from formflow.config import Settings, SetupError
from formflow.graph import email_key
from formflow.store import MongoStore


def _email(number):
    return {
        "internetMessageId": f"<{number}@x>", "webLink": "w",
        "receivedDateTime": f"{datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=number):%Y-%m-%dT%H:%M:%SZ}",
    }  # fmt: skip


def _decide(store, number, status="triaged", confidence="low", **more):
    key = f"k{number}"
    assert store.claim(key, _email(number))
    store.record(key, {"status": status, "confidence": confidence, "reasons": [], "requestType": "claim"} | more)


def test_totals_follow_every_change(env):  # noqa: F811
    for name in EMAILS:
        if name != "13-free-text-claim":
            env.run(name)
    env.run("01-claim")  # A repeat counts once.
    env.store.claim("open", _email(1))
    counts, decisions = env.store.counts(), everything(env.store, "decision")
    assert counts["total"] == len(decisions) == len(EMAILS)
    assert counts["triaged"] == sum(d["status"] == "triaged" for d in decisions)
    assert counts["high"] == sum(d.get("confidence") == "high" for d in decisions)
    assert counts["processing"] == 1 and sum(counts.values()) == 2 * counts["total"]


def test_filters_order_and_limit(new_store):
    store = new_store()
    for n in range(12):
        reasons = ["policy_not_found", "email_differs"] if n % 3 == 0 else ["schema_failed"]
        _decide(store, n, *(("workitem_created", "high") if n % 2 else ()), reasons=reasons)

    def found(limit=200, **filters):
        return [int(d["_id"][1:]) for d in store.find(filters, limit)]

    assert found() == list(range(11, -1, -1)) and found(limit=3) == [11, 10, 9]
    assert found(status="triaged") == [10, 8, 6, 4, 2, 0]
    assert found(reasons="email_differs") == [9, 6, 3, 0]
    assert found(status="triaged", reasons="email_differs") == [6, 0]
    assert found(confidence="high", requestType="claim", limit=2) == [11, 9]
    assert found(requestType="death_claim") == []


def test_values_come_back_unchanged(new_store):
    store = new_store()
    value = {"text": "é £ 2026-12-01", "none": None, "empty": "", "list": [], "yes": True, "n": 3, "f": 1.5, "at": store_module.now().replace(microsecond=0)}
    _decide(store, 1, extraction=value)
    decision = store.get("k1")
    assert decision["extraction"] == value and type(decision["extraction"]["n"]) is int
    assert decision["receivedAt"] == datetime(2026, 12, 1, 0, 1, tzinfo=UTC) and "leaseUntil" not in decision
    assert store.get("nope") is None and store.triage_item("nope") is None


def test_reviews(new_store):
    store = new_store()
    store.claim("k1", _email(1))
    assert not store.review("k1", "correct", "") and not store.review("nope", "correct", "")
    store.record("k1", {"status": "triaged"})
    assert store.review("k1", "correct", "") and store.get("k1")["review"]["verdict"] == "correct"
    assert store.get("nope") is None  # Nothing is created by mistake.


def test_daily_model_limit(new_store):
    store = new_store()
    assert [store.reserve_llm_request("groq", "m", 2) for _ in range(4)] == [True, True, False, False]
    store.add_llm_tokens("groq", "m", 10, 5)
    assert store.reserve_llm_request("groq", "other", 2) and not store.reserve_llm_request("groq", "none", 0)


def _at_once(work, times=8):
    results, threads = [], []
    for n in range(times):
        threads.append(threading.Thread(target=lambda n=n: results.append(work(n))))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def test_parallel_workers_never_share_an_email(new_store):
    store = new_store("support@example.com")
    if isinstance(store, dynamo.DynamoStore) and not ENDPOINT:
        pytest.skip("The imitation cannot run several threads. Set TEST_DYNAMODB_ENDPOINT.")
    assert sorted(_at_once(lambda n: store.claim("same", _email(1)))) == [False] * 7 + [True]
    assert all(_at_once(lambda n: store.claim(f"k{n}", _email(n))))
    _at_once(lambda n: store.record(f"k{n}", {"status": "triaged", "confidence": "low"}))
    assert store.counts() == {"total": 9, "high": 0, "medium": 0, "triaged": 8, "processing": 1}
    store.send_to_triage("k1", {"reasons": []}, {"subject": "s", "from": "f", "text": "t"})
    taken = [item for item in _at_once(lambda n: store.next_forward()) if item]
    assert len(taken) == 1 and taken[0]["forward"]["attempts"] == 1


def test_the_largest_forwarded_email_fits(new_store):
    from formflow.graph import MAX_FORWARD_CHARS

    store = new_store("support@example.com")
    store.send_to_triage("k", {"reasons": []}, {"subject": "s", "from": "f", "text": "😀" * MAX_FORWARD_CHARS})
    assert len(store.next_forward()["forward"]["text"]) == MAX_FORWARD_CHARS


@pytest.mark.parametrize("new_store", ["dynamodb"], indirect=True)
def test_copying_from_mongodb(env, new_store, monkeypatch):  # noqa: F811
    client = mongomock.MongoClient(tz_aware=True)
    old = MongoStore(client["formflow"], "support@example.com")
    target = env.store
    env.store = old
    for name in ("01-claim", "03-waiver-no-policy-number", "06-email-mismatch", "08-missing-description"):
        env.run(name)
    old.forward_sent(old.next_forward())
    old._save_bookmark("box", {"receivedAt": store_module.now(), "fullCheckAt": store_module.now()})
    client["internal_mock"]["workitems"].insert_one({"_id": "w", "workitemId": "WI-1"})
    saved = {}
    monkeypatch.setattr(database, "connect", lambda uri, name: client[name])
    monkeypatch.setattr(database, "open_store", lambda settings: target)
    monkeypatch.setattr(database, "open_workitems", lambda settings: saved.setdefault)
    for expected in ("Copied 4 decisions, 2 triaged emails", "Copied 0 decisions, 0 triaged emails"):
        assert expected in database.copy_from_mongodb(Settings(_env_file=None))
    assert target.counts() == old.counts() and saved == {"w": {"workitemId": "WI-1"}}
    for name in ("01-claim", "06-email-mismatch"):
        key = email_key(EMAILS[name])
        assert target.get(key) == old.get(key) and not target.is_new(key)
    target.forward_to = "support@example.com"
    assert target.next_forward()["_id"] == email_key(EMAILS["08-missing-description"])
    assert target.next_forward() is None  # The one already sent is not sent again.
    assert target._bookmark("box")


def test_a_missing_table_on_aws_is_explained(monkeypatch):
    from moto import mock_aws

    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "test")
    with mock_aws(), pytest.raises(SetupError, match="table not found"):
        database.open_store(Settings(_env_file=None, dynamodb_endpoint=""))


def test_the_local_database_never_uses_real_aws_keys(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "real")
    table = dynamo.connect(Settings(_env_file=None), "t")
    assert table.meta.client._request_signer._credentials.access_key == "local"
    assert table.meta.client.meta.endpoint_url == "http://localhost:8400"
