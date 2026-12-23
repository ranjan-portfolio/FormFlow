"""DynamoDB storage. Everything is in one table, and the start of each ID says what it is.

decision#<email>    status, confidence, reasons, every step and every LLM call
triage#<email>      an email handed to the support group
usage#<day>:<model> LLM requests and tokens
bookmark#<mailbox>  how far a mailbox has been read
counts              totals for the console, changed together with each decision
"""

import random
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import ClientError

from . import store as base
from .config import Settings, SetupError
from .store import Store, bucket

# DynamoDB has no date type, so times are stored as text that sorts correctly.
TIMES = {
    "at", "createdAt", "decidedAt", "fullCheckAt", "leaseUntil", "nextTryAt", "queueAt", "receivedAt",
}  # fmt: skip
LISTED = ["confidence", "reasons", "requestType", "workitemId", "review"]  # Shown in the console's list.
TOTALS = ("total", "high", "medium", "triaged", "processing")
INDEXES = {
    "by_kind": ("kind", "receivedAt", [*LISTED, "status"]),
    "by_status": ("status", "receivedAt", LISTED),
    "to_forward": ("queue", "queueAt", []),  # Holds only the emails that wait to be forwarded.
}


def connect(settings: Settings, table: str) -> Any:
    local = settings.dynamodb_endpoint.strip()
    # The local version accepts any key. Made-up ones make sure that no real AWS account is used.
    keys = {"aws_access_key_id": "local", "aws_secret_access_key": "local"} if local else {}
    config = Config(connect_timeout=5, read_timeout=10, retries={"mode": "standard", "max_attempts": 4})
    resource = boto3.resource(
        "dynamodb", region_name=settings.aws_region, endpoint_url=local or None, config=config, **keys
    )
    found = resource.Table(table)
    found.formflow_may_create = bool(local)
    return found


def create_table(table: Any, indexes: bool = True) -> None:
    """Create a missing table on the local version. On AWS, tables come from the deployment."""
    client = table.meta.client
    try:
        client.describe_table(TableName=table.name)
        return
    except client.exceptions.ResourceNotFoundException:
        if not getattr(table, "formflow_may_create", False):
            raise SetupError(f"DynamoDB table not found: {table.name}. Create it before starting FormFlow.") from None
    chosen = INDEXES if indexes else {}
    names = {"id"} | {name for pk, sk, _ in chosen.values() for name in (pk, sk)}
    extra = {}
    if chosen:
        extra["GlobalSecondaryIndexes"] = [
            {
                "IndexName": index,
                "KeySchema": [{"AttributeName": pk, "KeyType": "HASH"}, {"AttributeName": sk, "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "INCLUDE", "NonKeyAttributes": shown}
                if shown
                else {"ProjectionType": "KEYS_ONLY"},
            }
            for index, (pk, sk, shown) in chosen.items()
        ]
    try:
        client.create_table(
            TableName=table.name,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in sorted(names)],
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            **extra,
        )
    except client.exceptions.ResourceInUseException:
        pass  # Another service created it at the same moment.
    client.get_waiter("table_exists").wait(TableName=table.name, WaiterConfig={"Delay": 1, "MaxAttempts": 30})


def put_once(table: Any, key: str, values: dict[str, Any]) -> bool:
    try:
        table.put_item(Item={**_encode(values), "id": key}, ConditionExpression=Attr("id").not_exists())
        return True
    except ClientError as exc:
        return _condition_failed(exc)


class DynamoStore(Store):
    def __init__(self, table: Any, forward_to: str = ""):
        self.table, self.forward_to = table, forward_to

    def prepare(self) -> None:
        create_table(self.table)

    # Decisions ---------------------------------------------------------------
    def claim(self, email_key: str, email: dict[str, Any]) -> bool:
        lease = base.now() + base.LEASE
        new = {
            "messageId": email["internetMessageId"],
            "receivedAt": datetime.fromisoformat(email["receivedDateTime"]),
            "emailLink": email["webLink"],
            "status": "processing",
            "leaseUntil": lease,
        }
        if self._insert_decision(email_key, new):
            return True
        # A crashed run leaves "processing" behind. Once its lease ends, pick it up again.
        return self._update(
            f"decision#{email_key}",
            {"leaseUntil": lease},
            condition="#status = :processing AND #leaseUntil < :now",
            values={"processing": "processing", "now": base.now()},
        )

    def is_new(self, email_key: str) -> bool:
        found = self.get(email_key)
        return found is None or (found["status"] == "processing" and found["leaseUntil"] < base.now())

    def get(self, email_key: str) -> dict[str, Any] | None:
        return self._get(f"decision#{email_key}")

    def record(self, email_key: str, decision: dict[str, Any]) -> None:
        for _ in range(5):
            if not (old := self.get(email_key)):
                return
            before = bucket(old["status"], old.get("confidence"))
            after = bucket(decision.get("status", old["status"]), decision.get("confidence", old.get("confidence")))
            change = self._change(
                f"decision#{email_key}",
                decision | {"decidedAt": base.now()},
                remove=["leaseUntil"],
                condition="#status = :before",
                values={"before": old["status"]},
            )
            if self._together([{"Update": change}, *self._count({before: -1, after: 1} if before != after else {})]):
                return
        raise RuntimeError("The decision kept changing while it was being saved.")

    def add_trace(self, email_key: str, trace: dict[str, str]) -> None:
        self._update(f"decision#{email_key}", trace)

    def review(self, email_key: str, verdict: str, note: str) -> bool:
        return self._update(
            f"decision#{email_key}",
            {"review": {"verdict": verdict, "note": note, "at": base.now()}},
            condition="#status <> :processing",
            values={"processing": "processing"},
        )

    def find(self, filters: dict[str, str], limit: int = 200) -> list[dict[str, Any]]:
        others = dict(filters)
        if status := others.pop("status", None):
            query = {"IndexName": "by_status", "KeyConditionExpression": Key("status").eq(status)}
        else:
            query = {"IndexName": "by_kind", "KeyConditionExpression": Key("kind").eq("decision")}
        wanted = None
        for name, value in others.items():
            rule = Attr(name).contains(value) if name == "reasons" else Attr(name).eq(value)
            wanted = wanted & rule if wanted else rule
        if wanted:
            query["FilterExpression"] = wanted
        found: list[dict[str, Any]] = []
        for item in self._query(ScanIndexForward=False, **query):
            found.append(item)
            if len(found) == limit:
                break
        return found

    def counts(self) -> dict[str, int]:
        found = self._get("counts") or {}
        return {name: found.get(name, 0) for name in TOTALS}

    # Triage and forwarding ---------------------------------------------------
    def send_to_triage(self, email_key: str, item: dict[str, Any], original: dict[str, str]) -> None:
        if self.forward_to:
            waiting = {"status": "pending", "to": self.forward_to, "attempts": 0, "nextTryAt": base.now()}
            item = item | _queue(waiting | original)
        self._update(f"triage#{email_key}", item, first={"createdAt": base.now()}, must_exist=False)

    def triage_item(self, email_key: str) -> dict[str, Any] | None:
        return self._get(f"triage#{email_key}")

    def next_forward(self) -> dict[str, Any] | None:
        due = Key("queue").eq("pending") & Key("queueAt").lte(_encode(base.now()))
        for waiting in self._query(IndexName="to_forward", KeyConditionExpression=due):
            again = base.now() + base.LEASE
            # The condition stops two workers from taking the same email.
            taken = self._update(
                f"triage#{waiting['_id']}",
                {"queueAt": again},
                extra="#forward.#nextTryAt = :again, #forward.#to = :to, #forward.#attempts = #forward.#attempts + :one",
                names=["forward", "nextTryAt", "to", "attempts"],
                condition="#queueAt = :seen",
                values={"again": again, "to": self.forward_to, "one": 1, "seen": waiting["queueAt"]},
            )
            if taken:
                return self.triage_item(waiting["_id"])
        return None

    def _save_forward(self, email_key: str, on_triage: dict[str, Any], on_decision: dict[str, Any]) -> None:
        values = _queue(on_triage)
        self._update(f"triage#{email_key}", values, remove=[n for n in ("queue", "queueAt") if n not in values])
        self._update(f"decision#{email_key}", {"forward": on_decision})

    # LLM quota ---------------------------------------------------------------
    def reserve_llm_request(self, provider: str, model: str, daily_limit: int) -> bool:
        if daily_limit < 1:
            return False
        return self._update(
            f"usage#{self._usage_id(provider, model)}",
            {"provider": provider, "model": model},
            add={"requests": 1},
            condition="attribute_not_exists(#requests) OR #requests < :limit",
            values={"limit": daily_limit},
            must_exist=False,
        )

    def add_llm_tokens(self, provider: str, model: str, input_tokens: int, output_tokens: int) -> None:
        tokens = {"inputTokens": input_tokens, "outputTokens": output_tokens}
        self._update(f"usage#{self._usage_id(provider, model)}", {}, add=tokens)

    # Bookmark ----------------------------------------------------------------
    def _bookmark(self, source: str) -> dict[str, Any] | None:
        return self._get(f"bookmark#{source}")

    def _save_bookmark(self, source: str, change: dict[str, Any]) -> None:
        self._update(f"bookmark#{source}", change, must_exist=False)

    def _oldest_unfinished(self, since: datetime) -> datetime | None:
        rule = Key("status").eq("processing") & Key("receivedAt").gte(_encode(since))
        found = next(self._query(IndexName="by_status", KeyConditionExpression=rule, Limit=1), None)
        return found["receivedAt"] if found else None

    # Copying from MongoDB ----------------------------------------------------
    def import_decision(self, doc: dict[str, Any]) -> bool:
        return self._insert_decision(doc["_id"], {k: v for k, v in doc.items() if k != "_id"})

    def import_triage(self, doc: dict[str, Any]) -> bool:
        values = {k: v for k, v in doc.items() if k != "_id"}
        if "forward" in values:
            values |= _queue(values["forward"])
        return put_once(self.table, f"triage#{doc['_id']}", values)

    def import_other(self, kind: str, doc: dict[str, Any]) -> bool:
        return put_once(self.table, f"{kind}#{doc['_id']}", {k: v for k, v in doc.items() if k != "_id"})

    # Helpers -----------------------------------------------------------------
    def _insert_decision(self, email_key: str, values: dict[str, Any]) -> bool:
        item = {**_encode(values), "id": f"decision#{email_key}", "kind": "decision"}
        put = {"TableName": self.table.name, "Item": item, "ConditionExpression": "attribute_not_exists(id)"}
        counted = bucket(values["status"], values.get("confidence"))
        return self._together([{"Put": put}, *self._count({"total": 1, counted: 1})])

    def _count(self, changes: dict[str | None, int]) -> list[dict[str, Any]]:
        changes = {name: n for name, n in changes.items() if name in TOTALS}
        if not changes:
            return []
        return [{"Update": self._change("counts", {}, add=changes, must_exist=False)}]

    def _together(self, changes: list[dict[str, Any]]) -> bool:
        """Make every change or none. False means that a condition was not met."""
        for attempt in range(8):
            try:
                self.table.meta.client.transact_write_items(TransactItems=changes)
                return True
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
                reasons = {r.get("Code") for r in exc.response.get("CancellationReasons", [])}
                if "ConditionalCheckFailed" in reasons:
                    return False
                if attempt == 7 or "TransactionConflict" not in reasons:
                    raise
            time.sleep(random.uniform(0, 0.05 * 2**attempt))  # Another worker is changing the totals.
        return False

    def _change(
        self,
        key: str,
        put: dict[str, Any],
        *,
        first: dict[str, Any] | None = None,
        add: dict[str, int] | None = None,
        remove: list[str] | None = None,
        extra: str = "",
        names: list[str] | None = None,
        condition: str = "",
        values: dict[str, Any] | None = None,
        must_exist: bool = True,
    ) -> dict[str, Any]:
        """Build one update. `first` applies only if the value is not there yet."""
        first, add, remove = first or {}, add or {}, remove or []
        sets = [f"#{n} = :set_{n}" for n in put] + [f"#{n} = if_not_exists(#{n}, :set_{n})" for n in first]
        sets += [extra] if extra else []
        parts = ["SET " + ", ".join(sets)] if sets else []
        parts += ["ADD " + ", ".join(f"#{n} :add_{n}" for n in add)] if add else []
        parts += ["REMOVE " + ", ".join(f"#{n}" for n in remove)] if remove else []
        rules = (["attribute_exists(id)"] if must_exist else []) + ([f"({condition})"] if condition else [])
        in_condition = [word[1:] for word in condition.replace("(", " ").replace(")", " ").split() if word[0] == "#"]
        used = {*put, *first, *add, *remove, *(names or []), *in_condition}
        given = {f":set_{n}": _encode(v, n) for n, v in (put | first).items()}
        given |= {f":add_{n}": v for n, v in add.items()}
        given |= {f":{n}": _encode(v) for n, v in (values or {}).items()}
        change = {
            "TableName": self.table.name,
            "Key": {"id": key},
            "UpdateExpression": " ".join(parts),
            "ExpressionAttributeNames": {f"#{n}": n for n in used},
        }
        if given:
            change["ExpressionAttributeValues"] = given
        if rules:
            change["ConditionExpression"] = " AND ".join(rules)
        return change

    def _update(self, key: str, put: dict[str, Any], **options: Any) -> bool:
        """False means that the item does not exist or a condition was not met."""
        try:
            self.table.meta.client.update_item(**self._change(key, put, **options))
            return True
        except ClientError as exc:
            return _condition_failed(exc)

    def _get(self, key: str) -> dict[str, Any] | None:
        found = self.table.get_item(Key={"id": key}, ConsistentRead=True).get("Item")
        return _decode(found) if found else None

    def _query(self, **query: Any):
        while True:
            page = self.table.query(**query)
            yield from map(_decode, page["Items"])
            if not (last := page.get("LastEvaluatedKey")):
                return
            query["ExclusiveStartKey"] = last


def _condition_failed(exc: ClientError) -> bool:
    if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
        raise exc
    return False


def _queue(forward: dict[str, Any]) -> dict[str, Any]:
    """Only a waiting email gets the two values that place it in the to_forward index."""
    waiting = {"queue": "pending", "queueAt": forward["nextTryAt"]} if forward["status"] == "pending" else {}
    return {"forward": forward} | waiting


def _encode(value: Any, name: str = "") -> Any:
    if isinstance(value, dict):
        return {str(k): _encode(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_encode(v) for v in value]
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat(timespec="microseconds")
    if isinstance(value, float):
        return Decimal(str(value))
    return value


def _decode(item: dict[str, Any]) -> dict[str, Any]:
    out = _read(item)
    out["_id"] = out.pop("id").partition("#")[2]
    out.pop("kind", None)  # Needed only by the by_kind index.
    return out


def _read(value: Any, name: str = "") -> Any:
    if isinstance(value, dict):
        return {k: _read(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_read(v) for v in value]
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if name in TIMES and isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    return value
