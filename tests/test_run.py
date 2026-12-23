import pytest

from formflow import cli
from formflow.config import Settings


@pytest.mark.parametrize("mailbox", ["samples", "graph"])
def test_every_email_in_a_run_uses_the_same_workflow(monkeypatch, capsys, mailbox):
    """The first email once replaced the workflow, so all later ones failed."""
    workflow, used = object(), []
    emails = [{"internetMessageId": f"<{n}@example.com>", "webLink": f"file:///{n}"} for n in range(3)]

    def process(graph, store, email):
        used.append(graph)
        return {"status": "workitem_created", "confidence": "high", "workitemId": "WI-1"}

    monkeypatch.setattr(cli, "forward_address", lambda settings: "")
    monkeypatch.setattr(cli, "open_store", lambda settings, forward_to: None)
    monkeypatch.setattr(cli, "build_gateway", lambda settings, store: None)
    monkeypatch.setattr(cli, "build_graph", lambda *parts: workflow)
    monkeypatch.setattr(cli, "OutlookMailbox", lambda settings: None)
    monkeypatch.setattr(cli, "read_inbox", lambda folder: iter(emails))
    monkeypatch.setattr(cli, "read_new", lambda mailbox, store: iter(emails))
    monkeypatch.setattr(cli, "process", process)
    monkeypatch.setattr(cli, "forward", lambda settings, store: None)
    settings = Settings(_env_file=None, mailbox=mailbox)
    cli.run(settings, None)
    assert used == [workflow] * 3
    assert capsys.readouterr().out.count("workitem_created") == 3
