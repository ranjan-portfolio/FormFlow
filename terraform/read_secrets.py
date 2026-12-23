"""Print the named values from .env as JSON. deploy.sh pipes this into Secrets Manager."""

import json
import sys
from pathlib import Path

from dotenv import dotenv_values

if sys.stdout.isatty():
    sys.exit("This prints secrets, so it only writes to a pipe. Use: ./deploy.sh secrets")

env = dotenv_values(".env")
if "GRAPH_CERTIFICATE" in sys.argv and env.get("GRAPH_CERTIFICATE_FILE"):
    env["GRAPH_CERTIFICATE"] = Path(env["GRAPH_CERTIFICATE_FILE"]).read_text()
if missing := [key for key in sys.argv[1:] if not env.get(key)]:
    sys.exit(f"Not set in .env: {', '.join(missing)}")
print(json.dumps({key: env[key] for key in sys.argv[1:]}))
