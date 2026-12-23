"""Opens the database chosen in .env: DynamoDB, or MongoDB."""

from collections.abc import Callable
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from pymongo.errors import DuplicateKeyError, PyMongoError

from . import dynamo
from .config import Settings, SetupError
from .store import MongoStore, Store, connect

DATABASE_ERRORS = (PyMongoError, BotoCoreError, ClientError)
WORKITEMS = "internal_mock"


def open_store(settings: Settings, forward_to: str = "") -> Store:
    if settings.database == "mongodb":
        store: Store = MongoStore(connect(settings.mongodb_uri, settings.mongodb_db), forward_to)
    else:
        store = dynamo.DynamoStore(dynamo.connect(settings, settings.dynamodb_table), forward_to)
    store.prepare()
    return store


def open_workitems(settings: Settings) -> Callable[[str, dict[str, Any]], None]:
    """Where the mock workitem API saves. The real API has its own storage."""
    if settings.database == "mongodb":
        workitems = connect(settings.mongodb_uri, WORKITEMS)["workitems"]

        def save(key: str, workitem: dict[str, Any]) -> None:
            try:
                workitems.insert_one({"_id": key, **workitem})
            except DuplicateKeyError:
                pass

        return save
    table = dynamo.connect(settings, WORKITEMS)
    dynamo.create_table(table, indexes=False)
    return lambda key, workitem: dynamo.put_once(table, key, workitem)


def copy_from_mongodb(settings: Settings) -> str:
    """Safe to run again: what is already in DynamoDB is left as it is."""
    if settings.database != "dynamodb":
        raise SetupError("Set DATABASE=dynamodb in .env first.")
    store, source = open_store(settings), MongoStore(connect(settings.mongodb_uri, settings.mongodb_db))
    assert isinstance(store, dynamo.DynamoStore)
    copied = {
        "decisions": sum(store.import_decision(doc) for doc in source.decisions.find()),
        "triaged emails": sum(store.import_triage(doc) for doc in source.triage.find()),
        "days of LLM usage": sum(store.import_other("usage", doc) for doc in source.usage.find()),
        "bookmarks": sum(store.import_other("bookmark", doc) for doc in source.bookmarks.find()),
    }
    save = open_workitems(settings)
    for doc in (found := list(connect(settings.mongodb_uri, WORKITEMS)["workitems"].find())):
        save(doc.pop("_id"), doc)
    copied["mock workitems checked"] = len(found)
    return "Copied " + ", ".join(f"{n} {name}" for name, n in copied.items()) + "."
