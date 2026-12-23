import argparse
import logging
import sys
import time
from collections.abc import Iterator
from typing import Any

import httpx

from .clients import InternalApi
from .config import Settings, SetupError
from .database import DATABASE_ERRORS, copy_from_mongodb, open_store
from .evaluate import evaluate
from .forward import forward_address, forward_pending
from .gateway import build_gateway
from .graph import build_graph, email_key, process
from .mailbox import ImapMailbox, MailboxError, read_inbox
from .outlook import OutlookMailbox
from .store import Store
from .tracing import tracing


def run(settings: Settings, watch: int | None) -> None:
    forward_to = forward_address(settings)
    store = open_store(settings, forward_to)
    gateway = build_gateway(settings, store)
    if settings.mailbox != "samples":
        mailbox = OutlookMailbox(settings) if settings.mailbox == "graph" else ImapMailbox(settings)

        def emails():
            yield from read_new(mailbox, store)
    else:

        def emails():
            return read_inbox(settings.inbox_dir)

    with httpx.Client(base_url=settings.internal_api_url, timeout=10) as http:
        graph = build_graph(store, gateway, InternalApi(http))
        if watch:
            source = "the sample emails" if settings.mailbox == "samples" else settings.address
            print(f"Watching {source} every {watch} seconds.", flush=True)
            if forward_to:
                print(f"Forwarding low-confidence emails to {forward_to}.", flush=True)
        while True:
            try:
                with tracing(settings):
                    for email in emails():
                        state = process(graph, store, email)
                        if watch and state["status"] == "duplicate":
                            continue
                        # Outlook links are long, so show the start of the ID in the console's address.
                        outlook = settings.mailbox == "graph"
                        name = email_key(email)[:12] if outlook else email["webLink"].rsplit("/", 1)[-1]
                        outcome = state.get("workitemId") or ", ".join(state.get("reasons", []))
                        print(
                            f"{state['status']:<17} {state.get('confidence', '-'):<7} "
                            f"{outcome:<26} {name}",
                            flush=True,
                        )
            except MailboxError as exc:
                if not watch:
                    raise SystemExit(str(exc)) from exc
                print(f"{exc} Trying again in {watch} seconds.", flush=True)
            except DATABASE_ERRORS as exc:
                if not watch:
                    raise
                print(f"Database error ({type(exc).__name__}). Trying again in {watch} seconds.", flush=True)
            forward(settings, store)
            if not watch:
                return
            time.sleep(watch)


def read_new(mailbox: ImapMailbox | OutlookMailbox, store: Store) -> Iterator[dict[str, Any]]:
    """Read from the bookmark, and move it only after the caller has handled the last email."""
    since, full = store.read_from(mailbox.source, mailbox.days)
    yield from mailbox.read(lambda message: store.is_new(email_key(message)), since)
    store.move_bookmark(mailbox.source, mailbox.newest, mailbox.days, full)


def forward(settings: Settings, store: Store) -> None:
    """Forward what is waiting. Runs even after a mailbox error, and never stops the worker."""
    if not store.forward_to:
        return
    try:
        if sent := forward_pending(settings, store):
            print(f"Forwarded {sent} to {store.forward_to}.", flush=True)
    except DATABASE_ERRORS as exc:
        print(f"Database error while forwarding ({type(exc).__name__}).", flush=True)


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(prog="formflow")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="process every new email in the inbox")
    run_parser.add_argument("--watch", type=int, metavar="SECONDS", help="keep checking for new emails")
    eval_parser = commands.add_parser("eval", help="score models on the labelled samples")
    eval_parser.add_argument(
        "--model", action="append", default=[], metavar="PROVIDER:NAME", help="repeat to compare several models"
    )
    eval_parser.add_argument("--stored", action="store_true", help="score saved decisions, without calling a model")
    eval_parser.add_argument("--langsmith", action="store_true", help="also save the samples and scores in LangSmith")
    eval_parser.add_argument("--emails-per-day", type=int, default=3000, help="used for the monthly price")
    commands.add_parser("copy-mongodb", help="copy earlier results from MongoDB to DynamoDB")
    args = parser.parse_args()
    settings = Settings()
    try:
        if args.command == "run":
            run(settings, args.watch)
        elif args.command == "copy-mongodb":
            print(copy_from_mongodb(settings))
        else:
            print(evaluate(settings, args.model, args.stored, args.emails_per_day, args.langsmith))
    except SetupError as exc:
        print(exc, file=sys.stderr)
        sys.exit(2)
    except DATABASE_ERRORS as exc:
        raise SystemExit(f"Database error ({type(exc).__name__}). Is it running? Try: docker compose up -d") from exc
    except KeyboardInterrupt:
        pass
