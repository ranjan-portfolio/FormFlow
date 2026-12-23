"""Where decisions are kept: the record operations read, duplicate check, triage queue and LLM usage.

`Store` holds the rules that do not depend on the database. MongoDB is below, DynamoDB in dynamo.py.

decisions   one document per email: status, confidence, reasons, every step and every LLM call
triage      emails handed to the support group
llm_usage   requests and tokens per model per day
bookmarks   how far each mailbox has been read
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient, ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

LEASE = timedelta(minutes=10)
OVERLAP = timedelta(minutes=10)  # Mail servers can list an email a little after its received time.
FULL_CHECK = timedelta(days=1)
FORWARD_ATTEMPTS = 10  # About eight hours in all, waiting longer each time.


def now() -> datetime:
    return datetime.now(UTC)


def connect(uri: str, name: str) -> Database:
    return MongoClient(uri, serverSelectionTimeoutMS=5000, tz_aware=True)[name]


class Store:
    """Use `open_store` in database.py to get one."""

    forward_to: str

    # Each database provides these.
    def prepare(self) -> None:
        """Create what is missing, such as indexes."""
        raise NotImplementedError

    def claim(self, email_key: str, email: dict[str, Any]) -> bool:
        """Take ownership of an email. False means it is finished or another worker has it."""
        raise NotImplementedError

    def is_new(self, email_key: str) -> bool:
        """True if the email is unknown, or a crashed run left it unfinished."""
        raise NotImplementedError

    def get(self, email_key: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def record(self, email_key: str, decision: dict[str, Any]) -> None:
        raise NotImplementedError

    def add_trace(self, email_key: str, trace: dict[str, str]) -> None:
        raise NotImplementedError

    def send_to_triage(self, email_key: str, item: dict[str, Any], original: dict[str, str]) -> None:
        """`original` is the email's subject, from and text. It is kept only until it is forwarded."""
        raise NotImplementedError

    def triage_item(self, email_key: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def next_forward(self) -> dict[str, Any] | None:
        """Reserve one email to forward. If this run crashes, it is tried again after the lease."""
        raise NotImplementedError

    def review(self, email_key: str, verdict: str, note: str) -> bool:
        raise NotImplementedError

    def find(self, filters: dict[str, str], limit: int = 200) -> list[dict[str, Any]]:
        """Decisions that match, newest first."""
        raise NotImplementedError

    def counts(self) -> dict[str, int]:
        raise NotImplementedError

    def reserve_llm_request(self, provider: str, model: str, daily_limit: int) -> bool:
        """Count the request first, so parallel workers cannot pass the limit together."""
        raise NotImplementedError

    def add_llm_tokens(self, provider: str, model: str, input_tokens: int, output_tokens: int) -> None:
        raise NotImplementedError

    def _bookmark(self, source: str) -> dict[str, Any] | None:
        raise NotImplementedError

    def _save_bookmark(self, source: str, change: dict[str, Any]) -> None:
        raise NotImplementedError

    def _oldest_unfinished(self, since: datetime) -> datetime | None:
        raise NotImplementedError

    def _save_forward(self, email_key: str, on_triage: dict[str, Any], on_decision: dict[str, Any]) -> None:
        raise NotImplementedError

    # Forwarding --------------------------------------------------------------
    def forward_sent(self, item: dict[str, Any]) -> None:
        result = {"status": "sent", "to": item["forward"]["to"], "at": now()}
        self._save_forward(item["_id"], result, result)

    def forward_failed(self, item: dict[str, Any], error: str) -> str:
        attempts, at = item["forward"]["attempts"], now()
        result = {
            "status": "failed" if attempts >= FORWARD_ATTEMPTS else "pending",
            "to": item["forward"]["to"],
            "at": at,
            "error": error,
        }
        waiting = item["forward"] | result | {"nextTryAt": at + timedelta(minutes=2 ** (attempts - 1))}
        self._save_forward(item["_id"], waiting, result)
        return result["status"]

    # Mailbox bookmark --------------------------------------------------------
    def read_from(self, source: str, days: int) -> tuple[datetime, bool]:
        """Where to start reading, and whether this is the full check.

        Normally that is the bookmark. The first time, and then once a day, it is `days` back, to
        find emails that were moved into the folder later, such as from junk.
        """
        mark = self._bookmark(source) or {}
        start = now() - timedelta(days=days)
        full = "receivedAt" not in mark or mark["fullCheckAt"] < now() - FULL_CHECK
        if "receivedAt" in mark:
            bookmark = mark["receivedAt"] - OVERLAP
            start = min(start, bookmark) if full else bookmark
        return start, full

    def move_bookmark(self, source: str, newest: datetime | None, days: int, full: bool) -> None:
        """Call only when every email up to `newest` has been handled."""
        if not newest:
            return
        # An email that a crashed run left unfinished must stay ahead of the bookmark.
        unfinished = self._oldest_unfinished(now() - timedelta(days=days))
        times = [newest, now()] + ([unfinished] if unfinished else [])
        change = {"receivedAt": min(times)} | ({"fullCheckAt": now()} if full else {})
        self._save_bookmark(source, change)

    @staticmethod
    def _usage_id(provider: str, model: str) -> str:
        return f"{now():%Y-%m-%d}:{provider}:{model}"


def bucket(status: str | None, confidence: str | None) -> str | None:
    """Which total in the console a decision belongs to."""
    return confidence if status == "workitem_created" else status


class MongoStore(Store):
    def __init__(self, db: Database, forward_to: str = ""):
        self.db, self.forward_to = db, forward_to
        self.decisions, self.triage, self.usage = db["decisions"], db["triage"], db["llm_usage"]
        self.bookmarks = db["bookmarks"]

    def prepare(self) -> None:
        self.decisions.create_index([("receivedAt", DESCENDING)])
        for field in ("status", "confidence", "requestType", "reasons"):
            self.decisions.create_index([(field, ASCENDING), ("receivedAt", DESCENDING)])

    def claim(self, email_key: str, email: dict[str, Any]) -> bool:
        lease = {"status": "processing", "leaseUntil": now() + LEASE}
        try:
            self.decisions.insert_one(
                {
                    "_id": email_key,
                    "messageId": email["internetMessageId"],
                    "receivedAt": datetime.fromisoformat(email["receivedDateTime"]),
                    "emailLink": email["webLink"],
                    **lease,
                }
            )
            return True
        except DuplicateKeyError:
            # A crashed run leaves "processing" behind. Once its lease ends, pick it up again.
            return (
                self.decisions.find_one_and_update(
                    {"_id": email_key, "status": "processing", "leaseUntil": {"$lt": now()}},
                    {"$set": lease},
                )
                is not None
            )

    def is_new(self, email_key: str) -> bool:
        found = self.decisions.find_one({"_id": email_key}, {"status": 1, "leaseUntil": 1})
        return found is None or (found["status"] == "processing" and found["leaseUntil"] < now())

    def get(self, email_key: str) -> dict[str, Any] | None:
        return self.decisions.find_one({"_id": email_key})

    def triage_item(self, email_key: str) -> dict[str, Any] | None:
        return self.triage.find_one({"_id": email_key})

    def add_trace(self, email_key: str, trace: dict[str, str]) -> None:
        self.decisions.update_one({"_id": email_key}, {"$set": trace})

    def record(self, email_key: str, decision: dict[str, Any]) -> None:
        self.decisions.update_one(
            {"_id": email_key},
            {"$set": decision | {"decidedAt": now()}, "$unset": {"leaseUntil": ""}},
        )

    def send_to_triage(self, email_key: str, item: dict[str, Any], original: dict[str, str]) -> None:
        if self.forward_to:
            waiting = {"status": "pending", "to": self.forward_to, "attempts": 0, "nextTryAt": now()}
            item = item | {"forward": waiting | original}
        self.triage.update_one(
            {"_id": email_key}, {"$set": item, "$setOnInsert": {"createdAt": now()}}, upsert=True
        )

    def next_forward(self) -> dict[str, Any] | None:
        return self.triage.find_one_and_update(
            {"forward.status": "pending", "forward.nextTryAt": {"$lte": now()}},
            {"$set": {"forward.nextTryAt": now() + LEASE, "forward.to": self.forward_to}, "$inc": {"forward.attempts": 1}},
            sort=[("createdAt", ASCENDING)],
            return_document=ReturnDocument.AFTER,
        )

    def review(self, email_key: str, verdict: str, note: str) -> bool:
        review = {"verdict": verdict, "note": note, "at": now()}
        result = self.decisions.update_one(
            {"_id": email_key, "status": {"$ne": "processing"}}, {"$set": {"review": review}}
        )
        return result.matched_count == 1

    def find(self, filters: dict[str, str], limit: int = 200) -> list[dict[str, Any]]:
        return list(self.decisions.find(filters).sort("receivedAt", DESCENDING).limit(limit))

    def counts(self) -> dict[str, int]:
        group = {"$group": {"_id": {"s": "$status", "c": "$confidence"}, "n": {"$sum": 1}}}
        out = {"total": 0, "high": 0, "medium": 0, "triaged": 0, "processing": 0}
        for row in self.decisions.aggregate([group]):
            out["total"] += row["n"]
            name = bucket(row["_id"].get("s"), row["_id"].get("c"))
            if name in out:
                out[name] += row["n"]
        return out

    # LLM quota ---------------------------------------------------------------
    def reserve_llm_request(self, provider: str, model: str, daily_limit: int) -> bool:
        doc = self.usage.find_one_and_update(
            {"_id": self._usage_id(provider, model)},
            {"$inc": {"requests": 1}, "$set": {"provider": provider, "model": model}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        if doc["requests"] <= daily_limit:
            return True
        self.usage.update_one({"_id": doc["_id"]}, {"$inc": {"requests": -1}})
        return False

    def add_llm_tokens(self, provider: str, model: str, input_tokens: int, output_tokens: int) -> None:
        self.usage.update_one(
            {"_id": self._usage_id(provider, model)},
            {"$inc": {"inputTokens": input_tokens, "outputTokens": output_tokens}},
        )

    # Used by the rules in Store ----------------------------------------------
    def _bookmark(self, source: str) -> dict[str, Any] | None:
        return self.bookmarks.find_one({"_id": source})

    def _save_bookmark(self, source: str, change: dict[str, Any]) -> None:
        self.bookmarks.update_one({"_id": source}, {"$set": change}, upsert=True)

    def _oldest_unfinished(self, since: datetime) -> datetime | None:
        found = self.decisions.find_one(
            {"status": "processing", "receivedAt": {"$gte": since}}, sort=[("receivedAt", ASCENDING)]
        )
        return found["receivedAt"] if found else None

    def _save_forward(self, email_key: str, on_triage: dict[str, Any], on_decision: dict[str, Any]) -> None:
        self.triage.update_one({"_id": email_key}, {"$set": {"forward": on_triage}})
        self.decisions.update_one({"_id": email_key}, {"$set": {"forward": on_decision}})
