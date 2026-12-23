"""Mock of the internal policy and workitem APIs. Workitems are kept apart from the decisions."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Header
from pydantic import BaseModel

from .config import Settings
from .database import open_workitems
from .rules import same_code, same_name


class PolicySearch(BaseModel):
    policyNo: str | None = None
    firstName: str = ""
    lastName: str = ""
    postcode: str = ""


def find_policies(policies: list[dict[str, Any]], query: PolicySearch) -> list[dict[str, Any]]:
    if query.policyNo:
        return [p for p in policies if same_code(p["policyNo"], query.policyNo)]
    return [
        p
        for p in policies
        if same_name(p["firstName"], query.firstName)
        and same_name(p["lastName"], query.lastName)
        and same_code(p["postcode"], query.postcode)
    ]


def create_app(policies: list[dict[str, Any]], save: Callable[[str, dict[str, Any]], Any]) -> FastAPI:
    """`save` keeps a workitem under its key, and must ignore a key it already has."""
    app = FastAPI(title="Mock internal APIs")

    # A POST search keeps names and policy numbers out of URLs, and so out of access logs.
    @app.post("/policies/search")
    def search(query: PolicySearch) -> list[dict[str, Any]]:
        return find_policies(policies, query)

    @app.post("/workitems", status_code=201)
    def create(workitem: dict[str, Any], idempotency_key: str = Header()) -> dict[str, str]:
        workitem_id = f"WI-{idempotency_key[:8].upper()}"
        save(idempotency_key, {"workitemId": workitem_id, "createdAt": datetime.now(UTC), **workitem})
        return {"workitemId": workitem_id}

    return app


def app() -> FastAPI:
    settings = Settings()
    policies = json.loads(settings.policies_file.read_text())
    return create_app(policies, open_workitems(settings))
