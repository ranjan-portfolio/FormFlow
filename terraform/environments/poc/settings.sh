# Settings that deploy.sh passes to every module.
NAME=formflow-poc
REGION=eu-west-2 # London

# Optional: deploy.sh then refuses to run against any other AWS account.
ACCOUNT_ID=

# Values that `deploy.sh secrets` copies from FormFlow's .env to Secrets Manager for the worker.
# For Outlook, replace IMAP_PASSWORD with GRAPH_CERTIFICATE. It is read from GRAPH_CERTIFICATE_FILE.
SECRET_KEYS="IMAP_PASSWORD GROQ_API_KEY GEMINI_API_KEY LANGSMITH_API_KEY"
