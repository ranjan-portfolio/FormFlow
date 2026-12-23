"""Operations console: find a decision, see why it was made, and mark it right or wrong."""

from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .config import Settings
from .database import open_store
from .rules import REASONS
from .schemas import DETAILS_BY_TYPE
from .store import Store

TYPES = [*DETAILS_BY_TYPE, "other"]


def create_app(store: Store) -> FastAPI:
    app = FastAPI(title="FormFlow operations", docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(Path(__file__).parent / "templates")
    templates.env.filters["label"] = lambda v: REASONS.get(v) or str(v).replace("_", " ").capitalize()
    templates.env.filters["when"] = lambda d: f"{d:%d %b %Y %H:%M} UTC" if d else ""

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, status: str = "", confidence: str = "", requestType: str = "", reasons: str = ""):
        chosen = {"status": status, "confidence": confidence, "requestType": requestType, "reasons": reasons}
        rows = store.find({k: v for k, v in chosen.items() if v})
        options = {
            "status": ["workitem_created", "triaged", "processing"],
            "confidence": ["high", "medium", "low"],
            "requestType": TYPES,
            "reasons": list(REASONS),
        }
        context = {"rows": rows, "chosen": chosen, "options": options, "counts": store.counts()}
        return templates.TemplateResponse(request, "index.html", context)

    @app.get("/decisions/{key}", response_class=HTMLResponse)
    def detail(request: Request, key: str):
        if not (decision := store.get(key)):
            raise HTTPException(404, "Decision not found")
        return templates.TemplateResponse(request, "detail.html", {"d": decision})

    @app.post("/decisions/{key}/review")
    def review(
        key: str,
        verdict: Annotated[Literal["correct", "incorrect"], Form()],
        note: Annotated[str, Form(max_length=1000)] = "",
    ):
        if not store.review(key, verdict, note.strip()):
            raise HTTPException(404, "No finished decision to review")
        return RedirectResponse(f"/decisions/{key}", status_code=303)

    return app


def app() -> FastAPI:
    return create_app(open_store(Settings()))
