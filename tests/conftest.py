"""Every test that stores something runs twice: on DynamoDB and on MongoDB.

DynamoDB is imitated in memory. To use the real local version instead:
TEST_DYNAMODB_ENDPOINT=http://localhost:8400 uv run pytest
"""

import os
from uuid import uuid4

import mongomock
import pytest
from moto import mock_aws

from formflow import dynamo
from formflow.config import Settings
from formflow.dynamo import DynamoStore
from formflow.store import MongoStore

ENDPOINT = os.environ.get("TEST_DYNAMODB_ENDPOINT", "")


@pytest.fixture(params=["dynamodb", "mongodb"])
def new_store(request, monkeypatch):
    """Call it to get an empty store."""
    if request.param == "mongodb":
        yield lambda forward_to="": MongoStore(mongomock.MongoClient(tz_aware=True)["formflow"], forward_to)
        return
    tables = []

    def make(forward_to=""):
        table = dynamo.connect(Settings(_env_file=None, dynamodb_endpoint=ENDPOINT), f"test-{uuid4().hex}")
        table.formflow_may_create = True
        tables.append(table)
        store = DynamoStore(table, forward_to)
        store.prepare()
        return store

    if ENDPOINT:
        yield make
        for table in tables:
            table.delete()
        return
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "test")
    with mock_aws():
        yield make


def everything(store, kind):
    """All stored items of one kind: decision or triage."""
    if isinstance(store, MongoStore):
        return list({"decision": store.decisions, "triage": store.triage}[kind].find())
    items = store.table.scan(ConsistentRead=True)["Items"]
    return [dynamo._decode(i) for i in items if i["id"].startswith(f"{kind}#")]
