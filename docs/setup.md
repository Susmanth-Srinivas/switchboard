# Google Cloud setup

About 15 minutes, done once. Run these in a terminal on your own machine.
You need the [gcloud CLI](https://docs.cloud.google.com/sdk/docs/install) and
[uv](https://docs.astral.sh/uv/).

## 1. Create the project

A separate project keeps all Switchboard spending in one place, and deleting the
project later removes everything at once. The project id must be unique across Google Cloud.

Run these one block at a time. First sign in, which opens your browser:

```bash
gcloud auth login
```

Pick your own project id in place of `switchboard-yourname`, then create the project:

```bash
export PROJECT_ID=switchboard-yourname
gcloud projects create $PROJECT_ID
gcloud config set project $PROJECT_ID
```

List your billing accounts. If the list is empty, create one in the
[billing console](https://console.cloud.google.com/billing) first.

```bash
gcloud billing accounts list
```

Copy the ACCOUNT_ID from that list into the first line here:

```bash
export BILLING_ACCOUNT=paste-the-account-id
gcloud billing projects link $PROJECT_ID --billing-account=$BILLING_ACCOUNT
```

If you open a new terminal window later, run both `export` lines again.

## 2. Turn on the APIs

```bash
gcloud services enable \
  bigquery.googleapis.com \
  aiplatform.googleapis.com \
  billingbudgets.googleapis.com \
  iamcredentials.googleapis.com
```

`aiplatform` serves Gemini. `iamcredentials` lets you act as a service account in step 5.

## 3. Budget alert

This emails the billing admins at 50, 90 and 100 percent of 25 per month, in your
billing currency.

```bash
gcloud billing budgets create \
  --billing-account=$BILLING_ACCOUNT \
  --display-name="Switchboard monthly" \
  --budget-amount=25 \
  --filter-projects=projects/$PROJECT_ID \
  --threshold-rule=percent=0.5 \
  --threshold-rule=percent=0.9 \
  --threshold-rule=percent=1.0 \
  --threshold-rule=percent=1.0,basis=forecasted-spend
```

A budget only sends email. It does not stop spending. Step 4 and the limits in the code do that.

## 4. Daily BigQuery limit

The default limit is 200 TiB a day, which could cost over 1,000 dollars. Lower it to 1 TiB,
which costs at most 6.25 dollars a day.

1. Open [Quotas](https://console.cloud.google.com/iam-admin/quotas) for the project.
2. Filter by service, BigQuery API.
3. Select **Query usage per day**, click **Edit**, enter 1 TiB and submit.

## 5. A read only identity

The agent runs as a service account that can start queries and call Gemini, and nothing else.
It has no write role on any dataset. It can still read the public datasets, because those are
open to every signed in account.

```bash
export SA=switchboard-agent@$PROJECT_ID.iam.gserviceaccount.com
gcloud iam service-accounts create switchboard-agent
gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$SA --role=roles/bigquery.jobUser --condition=None
gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$SA --role=roles/aiplatform.user --condition=None
gcloud projects add-iam-policy-binding $PROJECT_ID --member=serviceAccount:$SA --role=roles/serviceusage.serviceUsageConsumer --condition=None
```

Let your own account act as the service account, so no key file is needed:

```bash
gcloud iam service-accounts add-iam-policy-binding $SA --member=user:$(gcloud config get-value account) --role=roles/iam.serviceAccountTokenCreator
gcloud auth application-default login --impersonate-service-account=$SA
```

New permissions can take a few minutes to work.

## 6. Run the project

Copy `.env.example` to `.env` and put your project id in it. Then load it and install:

```bash
source .env
uv sync
```

Download the benchmark, then dry run the reference queries, which is free and prints the
total scan size:

```bash
uv run python -m evals.benchmark
uv run python -m evals.check_references
```

Run the reference queries, then write `data/split.json`:

```bash
uv run python -m evals.check_references --run
uv run python -m evals.make_split
```

Run the baseline on three questions, then on all of dev:

```bash
uv run python -m evals.run --name baseline-smoke --split dev --limit 3
uv run python -m evals.run --name baseline-dev --split dev
```

Look at the cost of the three question run before you start the full one.

## 7. Run the LangGraph agent

This agent gets its tools from an MCP Toolbox server, so start that first. `uvx` downloads the
server the first time. It listens on your machine only. Leave it running in its own terminal:

```bash
source .env
uvx toolbox-server@1.21.0 --config tools.yaml --port 5050 --allowed-hosts 127.0.0.1:5050
```

In a second terminal, run three questions, then all of dev:

```bash
source .env
uv run python -m evals.run --name langgraph-smoke --split dev --limit 3 --agent langgraph
uv run python -m evals.run --name langgraph-dev --split dev --agent langgraph
```

Stop the server with Ctrl C when you are done.

## 8. Run the planner over A2A

This takes three terminals. Start the Toolbox server from step 7 in the first one.

In the second, start the SQL agent as an A2A server on port 8001. It listens on your machine only:

```bash
source .env
uv run python -m switchboard.sql_agent_server
```

In the third, read its agent card, then ask the planner one question:

```bash
source .env
curl -s http://127.0.0.1:8001/.well-known/agent-card.json
uv run python -m switchboard.planner "Which corpus has the most distinct words?" bigquery-public-data.samples
```

Then run three questions, then all of dev:

```bash
uv run python -m evals.run --name planner-smoke --split dev --limit 3 --agent planner
uv run python -m evals.run --name planner-dev --split dev --agent planner
```

Restart the SQL agent server after changing its code. Stop both servers with Ctrl C.

## 9. Run with the verifier

This takes four terminals. Start the Toolbox server from step 7 and the SQL agent from step 8. In
the third, start the verifier as an A2A server on port 8002:

```bash
source .env
uv run python -m switchboard.verifier
```

In the fourth, run three questions, then all of dev, then the trajectory report:

```bash
source .env
uv run python -m evals.run --name verifier-smoke --split dev --limit 3 --agent verifier
uv run python -m evals.run --name verifier-dev --split dev --agent verifier
uv run python -m evals.trajectory runs/verifier-dev
```

To test the verifier alone on the queries of all earlier dev runs, only the Toolbox server has to
run. The second command tries another model and thinking level:

```bash
uv run python -m evals.replay_verifier --name default
uv run python -m evals.replay_verifier --name lite-high --model gemini-3.5-flash-lite --thinking high
```
