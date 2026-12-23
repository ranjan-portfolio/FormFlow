# FormFlow

A proof of concept that reads web form emails, extracts the request with an LLM, finds the policy and creates a workitem. Anything it cannot confirm goes to a person.

**Use fake data only.** Content sent on Gemini's free tier is used to improve Google products.

## Workflow

    receive > extract > check > find policy > validate > create workitem > record
        \________\_________\__________\___________\__________\____> triage > record

| Step | What it does | File |
|---|---|---|
| Receive | Cleans the HTML, skips emails already handled | `sanitize.py`, `store.py` |
| Extract | The only LLM step: email to JSON | `gateway.py` |
| Check | Applies the rules for the request type and rejects values that are not in the email | `schemas.py`, `rules.py` |
| Find policy | By policy number, then by name and postcode | `clients.py` |
| Validate | Scores high, medium or low with fixed rules | `rules.py` |
| Create | Calls the workitem API; safe to retry | `clients.py` |

## Run it

You need uv and Docker.

1. Create your settings file, `.env`.
2. Decide where emails come from: the samples (default), or [a real mailbox](#read-a-real-mailbox).
3. Add a free key from [Groq](https://console.groq.com/keys), [Gemini](https://aistudio.google.com/apikey), or both.
4. Optional: turn on [tracing](#tracing) with Langfuse or LangSmith.
5. Start everything: `docker compose up -d --build`. New emails are now processed automatically. To follow along, run `docker compose logs -f worker`. After changing `.env`, run `docker compose up -d` again.
6. Score the models on the labelled samples: `uv run formflow eval` ([details](#compare-models))
7. Open the console: http://localhost:8100

To try it without a key, use `LLM_PROVIDERS=offline uv run formflow run`. This reads labels in the email and uses no LLM.

Handled emails are skipped. To process the samples again, clear everything with `docker compose down -v`, then start again.

Run the tests with `uv run pytest`. Everything that stores data is tested on DynamoDB and MongoDB. To use the local DynamoDB instead of an imitation, add `TEST_DYNAMODB_ENDPOINT=http://localhost:8400`; the tests use their own tables and remove them.

## Read a real mailbox

FormFlow can read any mailbox that supports IMAP, such as IONOS. Use a separate mailbox and fake data. Add this to `.env`:

    MAILBOX=imap
    IMAP_HOST=imap.ionos.co.uk
    IMAP_USER=forms@example.com
    IMAP_PASSWORD=
    IMAP_ALLOWED_SENDERS=sender@example.com

- Only emails from `IMAP_ALLOWED_SENDERS` are downloaded. Separate addresses with commas, or use `@example.com` for a whole domain. The setting is required because email text is sent to the LLM provider.
- The mailbox is opened read-only. Nothing is deleted, moved or marked as read.
- It remembers the last email it read and continues from there, so nothing is missed while it is off. The bookmark moves only after every email before it has been handled.
- The first check looks at the last 7 days of `INBOX` (`IMAP_DAYS`, `IMAP_FOLDER`). This is repeated once a day, to find emails that were moved in later, such as from junk, and after `IMAP_ALLOWED_SENDERS` changes.
- To go back to the sample emails, set `MAILBOX=samples`.

### Read an Outlook mailbox

FormFlow can use a Microsoft 365 business mailbox through Microsoft Graph instead. Personal Outlook.com accounts do not work. An administrator sets it up once: see [docs/outlook-setup.md](docs/outlook-setup.md). Then change `.env`:

    MAILBOX=graph
    GRAPH_TENANT_ID=
    GRAPH_CLIENT_ID=
    GRAPH_CERTIFICATE_FILE=secrets/graph.pem
    GRAPH_MAILBOX=forms@example.com
    GRAPH_ALLOWED_SENDERS=sender@example.com

The web form and forwarding then send through Outlook too. The same limits apply as for IMAP: only allowed senders, the same bookmark (with `GRAPH_DAYS` for the full check), and nothing in the mailbox is changed. To go back, set `MAILBOX=imap`.

### Test web form

Open http://localhost:8300, choose a request type and a test, then press **Submit**. The form fills in a made-up customer and shows the expected result. Submitting emails the form from the mailbox to itself, so add its address to `IMAP_ALLOWED_SENDERS` or `GRAPH_ALLOWED_SENDERS`.

With IMAP, it sends through `smtp.ionos.co.uk` on port 465. For another provider, set `SMTP_HOST` and `SMTP_PORT`. The forms are defined in `web_form.py`.

### Forward low-confidence emails

Set `TRIAGE_EMAIL` in `.env` to a different mailbox, and every new email that goes to triage is forwarded there with the reason, a link to the decision and the original text. Attachments and formatting are not included.

- It sends from the mailbox that FormFlow reads. The sample emails are never forwarded.
- If sending fails, it is tried 10 times over about eight hours. The console then shows that it could not be sent.
- The email's text is kept in the database only until it has been forwarded.

## Tracing

A trace shows each step and AI call for one email, with times, models, tokens and errors. All customer text is replaced with `[masked]` before it is sent. If both tools are set up, only Langfuse is used.

**Langfuse:** create a project at [Langfuse Cloud](https://cloud.langfuse.com), or run your own server. Add its keys to `.env`:

    LANGFUSE_PUBLIC_KEY=pk-lf-...
    LANGFUSE_SECRET_KEY=sk-lf-...
    LANGFUSE_BASE_URL=https://cloud.langfuse.com

`LANGFUSE_BASE_URL` must match the region of your account. The default is the EU.

**LangSmith:** set `LANGSMITH_API_KEY`. `LANGSMITH_ENDPOINT` must match your account's region, or LangSmith answers `403 Forbidden`: `https://api.smith.langchain.com` (US), or the same address starting `https://aws.`, `https://eu.` or `https://apac.`

## Compare models

`formflow eval` runs the 23 labelled samples and scores the answers. It uses made-up data, leaves no decisions or triage behind, and counts towards your daily model limit.

| Score | Question it answers | How it is measured |
|---|---|---|
| Accuracy | Are the facts right? | Request type, name, policy number, postcode, email, dates, funds and percentages match the label |
| Groundedness | Did it come from the email? | Each value returned is found in the email. Free text needs 80% of its words there, and every number |
| Relevance | Is it the right information? | The details this request needs are filled and on the point, and nothing extra is added |
| Price | What does it cost? | Tokens used, including retries, at the list prices in `data/prices.json` |

"Right outcome" is the final result: workitem or triage, with the right confidence and reasons.

    uv run formflow eval                                      # the models in .env, with their fallbacks
    uv run formflow eval --model groq:openai/gpt-oss-20b --model gemini:gemini-3.5-flash-lite
    uv run formflow eval --stored                             # sample decisions already saved; no model calls
    uv run formflow eval --langsmith                          # also save the scores in LangSmith

The scores use fixed rules, not a second model, so the same answer always gets the same score. The limit is that free text is compared by words: a correct answer in different words can lose marks, so read the listed problems before you reject a model.

**In LangSmith:** with `--langsmith`, the samples are saved as the dataset `formflow-samples`, and each model becomes an experiment with one column per score. Open the dataset, select the experiments and choose Compare. `usd_per_1000_emails` is the price of 1,000 emails. Each run uses about 23 traces per model.

Samples are sent to LangSmith unmasked, so keep only made-up emails in `data/inbox`. Traces of real emails are still masked.

**OpenAI (paid):** put `OPENAI_API_KEY` in `.env`, then run `uv run formflow eval --model openai:gpt-6-luna`. FormFlow uses OpenAI for real emails only if you add `openai` to `LLM_PROVIDERS`; `OPENAI_MODEL` chooses the model.

To add a model, add its price to `data/prices.json`. A new provider also needs an entry in `make_model` in `gateway.py`.

## Where decisions are stored

FormFlow uses DynamoDB by default. Locally that is Amazon's own local version, which runs in Docker, needs no AWS account and costs nothing. Everything is in one table, `formflow`, and the start of each ID says what it is:

- `decision`: one document per email, with outcome, confidence, reasons, extracted data, raw LLM reply, every LLM attempt, every step, the trace ID and the ops review
- `triage`: emails for the support group
- `usage`: requests and tokens per model per day
- `bookmark`: how far each mailbox has been read

The console shows the same data, with filters. Marking decisions correct or incorrect builds the accuracy record needed before phase 2.

**On AWS:** set `DYNAMODB_ENDPOINT=` (empty) and `AWS_REGION`. The service's IAM role gives access, so there is no password. The deployment must create the table with its three indexes, as defined in `dynamo.py`.

**MongoDB instead:** set `DATABASE=mongodb` in `.env` and run `docker compose --profile mongodb up -d`. The two databases do not share data. To copy earlier results from MongoDB to DynamoDB, start MongoDB with `docker compose --profile mongodb up -d mongo`, then run `docker compose run --rm worker formflow copy-mongodb`.

## Add a web form

1. In `schemas.py`, add the request type, its fields and its rule.
2. In `gateway.py`, describe the type in the prompt and change `PROMPT_VERSION`.
3. To test it by hand, add the form to `FORMS` in `web_form.py`.
4. Add a sample email to `data/inbox` and its expected result to `data/labels.json`. Under `details`, give dates, funds and percentages exactly, and for free text the words the answer must contain.

## Sample emails

`data/inbox` holds 23 emails with made-up people. Samples 14 to 23 follow the fields of six public Aviva forms: claim notification, death claim, general enquiries, total permanent disability, waiver of premium and income protection. The email layout is a guess based on the form field names, so replace it once you have a real, anonymised notification email.

Death claims always go to triage unless the claimant's email is the one on the policy, because the claimant is normally someone else.

## Not built yet

- Microsoft Graph notifications. FormFlow checks the mailbox every 30 seconds instead. The Outlook option is tested against a stand-in for Microsoft, not yet a real mailbox.
- Sign-in to Microsoft without a certificate, using the identity of the Azure or AWS service it runs on.
- Real policy and workitem APIs. `mock_api.py` stands in for them.
- Azure AI Foundry or Bedrock. The app refuses to use Groq, Gemini or OpenAI when `APP_ENV=production`.
- Sign-in for the console and the local database. Both are reachable only from this machine.

## Deploy to AWS

See [terraform/README.md](terraform/README.md).
