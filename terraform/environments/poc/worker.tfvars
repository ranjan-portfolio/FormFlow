poll_seconds = 30

# The same names as in .env. Never put a password or key here: see SECRET_KEYS in settings.sh.
worker_settings = {
  APP_ENV       = "poc" # Made-up data only: "production" refuses Groq and Gemini.
  LLM_PROVIDERS = "groq,gemini"

  MAILBOX              = "imap"
  IMAP_HOST            = "imap.ionos.co.uk"
  IMAP_USER            = "CHANGE_ME"
  IMAP_ALLOWED_SENDERS = "CHANGE_ME"
  IMAP_DAYS            = "1" # The new database is empty, so older emails would be handled again.
  TRIAGE_EMAIL         = ""  # Low-confidence emails are forwarded here. Empty means off.

  LANGSMITH_PROJECT  = "formflow-poc-aws"
  LANGSMITH_ENDPOINT = "CHANGE_ME" # Copy it from .env.

  # For Outlook, use these instead of the IMAP lines:
  # MAILBOX               = "graph"
  # GRAPH_TENANT_ID       = ""
  # GRAPH_CLIENT_ID       = ""
  # GRAPH_MAILBOX         = ""
  # GRAPH_ALLOWED_SENDERS = ""
}
