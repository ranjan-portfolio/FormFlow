from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class SetupError(SystemExit):
    """Something in .env needs fixing. Trying again will not help."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "local"

    llm_providers: str = "groq,gemini"
    groq_api_key: SecretStr = SecretStr("")
    groq_small_model: str = "openai/gpt-oss-20b"
    groq_large_model: str = "openai/gpt-oss-120b"
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.5-flash-lite"
    openai_api_key: SecretStr = SecretStr("")  # Paid. Used only if LLM_PROVIDERS includes openai, or by eval.
    openai_model: str = "gpt-6-luna"
    llm_attempts_per_model: int = 2
    llm_requests_per_minute: float = 5
    llm_requests_per_day: int = 100

    # Traces go to Langfuse when its keys are set, otherwise to LangSmith, otherwise nowhere.
    langfuse_public_key: str = ""
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_base_url: str = "https://cloud.langfuse.com"  # EU region

    langsmith_api_key: SecretStr = SecretStr("")
    langsmith_project: str = "formflow-poc"
    langsmith_endpoint: str = "https://api.smith.langchain.com"

    database: Literal["dynamodb", "mongodb"] = "dynamodb"
    # The local DynamoDB. On AWS, set it to nothing: the service's own role then gives access.
    dynamodb_endpoint: str = "http://localhost:8400"
    dynamodb_table: str = "formflow"
    aws_region: str = "eu-west-2"  # London
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_db: str = "formflow"
    internal_api_url: str = "http://localhost:8200"

    mailbox: Literal["samples", "imap", "graph"] = "samples"
    imap_host: str = "imap.ionos.co.uk"
    imap_port: int = 993
    imap_user: str = ""
    imap_password: SecretStr = SecretStr("")
    imap_folder: str = "INBOX"
    imap_allowed_senders: str = ""  # Required for imap. Addresses, or @domain, separated by commas.
    imap_days: int = 7  # How far back to look.
    # Outlook through Microsoft Graph. See docs/outlook-setup.md.
    graph_tenant_id: str = ""
    graph_client_id: str = ""
    graph_certificate_file: str = ""  # Private key and certificate in one PEM file.
    graph_client_secret: SecretStr = SecretStr("")  # Only if there is no certificate.
    graph_mailbox: str = ""
    graph_folder: str = "inbox"  # A standard folder name such as inbox, or a folder ID.
    graph_allowed_senders: str = ""  # Required for graph.
    graph_days: int = 7

    # The web form and triage forwarding send through the same account as the mailbox.
    smtp_host: str = "smtp.ionos.co.uk"
    smtp_port: int = 465
    triage_email: str = ""  # Low-confidence emails are forwarded here. Empty means off.
    console_url: str = "http://localhost:8100"

    inbox_dir: Path = Path("data/inbox")
    policies_file: Path = Path("data/policies.json")
    labels_file: Path = Path("data/labels.json")
    prices_file: Path = Path("data/prices.json")

    @property
    def address(self) -> str:
        """The mailbox that FormFlow reads and sends from."""
        return (self.graph_mailbox if self.mailbox == "graph" else self.imap_user).strip()
