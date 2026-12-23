"""Client for the internal policy (read only) and workitem (create only) APIs."""

import time
from typing import Any

import httpx


class ApiError(Exception):
    pass


class InternalApi:
    def __init__(self, http: httpx.Client, attempts: int = 3, sleep=time.sleep):
        self._http, self._attempts, self._sleep = http, attempts, sleep

    def _call(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        for attempt in range(1, self._attempts + 1):
            try:
                response = self._http.request(method, url, **kwargs)
                if response.status_code < 500 and response.status_code != 429:
                    return response
                problem = f"HTTP {response.status_code}"
            except httpx.TransportError as exc:
                problem = type(exc).__name__
            if attempt < self._attempts:
                self._sleep(2 ** (attempt - 1))
        raise ApiError(problem)

    def policy_by_number(self, policy_no: str) -> dict[str, Any] | None:
        response = self._call("POST", "/policies/search", json={"policyNo": policy_no})
        matches = self._json(response)
        return matches[0] if len(matches) == 1 else None

    def policies_by_name(self, first_name: str, last_name: str, postcode: str) -> list[dict[str, Any]]:
        body = {"firstName": first_name, "lastName": last_name, "postcode": postcode}
        return self._json(self._call("POST", "/policies/search", json=body))

    def create_workitem(self, email_key: str, workitem: dict[str, Any]) -> str:
        """Safe to retry: the same Idempotency-Key always returns the same workitem."""
        response = self._call("POST", "/workitems", json=workitem, headers={"Idempotency-Key": email_key})
        return self._json(response)["workitemId"]

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        if response.status_code >= 400:
            raise ApiError(f"HTTP {response.status_code}")
        return response.json()
