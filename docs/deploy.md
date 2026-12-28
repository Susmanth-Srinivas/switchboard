# Deploy to Cloud Run

The setup is done once, in about 15 minutes. After that, one click deploys and one click tears
down. Do [setup.md](setup.md) first.

The Terraform code is split in two, because the two parts live for different lengths of time:

| Part | What is in it | Applied by | Lives |
| --- | --- | --- | --- |
| `infra/base` | Service accounts, roles, the GitHub sign in, image registry, log table | You, from your machine | Until the project ends |
| `infra/services` | The three Cloud Run services and who can call whom | GitHub Actions | One day |

## 1. Install Terraform

```bash
brew install hashicorp/tap/terraform
```

## 2. Sign Terraform in as you

On this machine, programs run as the read only agent account from setup.md, and that account cannot
create anything. This line gives Terraform your own login instead, for one hour and in this
terminal only:

```bash
gcloud config set project switchboard-susmanth
export GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token)
```

## 3. Create the state bucket

Terraform writes down what it created in a state file. Your machine and GitHub Actions both need
it, so it goes in a bucket. The bucket has to exist before Terraform can use it, which is why
Terraform does not create it. Versioning keeps old copies in case one gets damaged.

```bash
gcloud services enable cloudresourcemanager.googleapis.com serviceusage.googleapis.com iam.googleapis.com
gcloud storage buckets create gs://switchboard-susmanth-terraform --location=us-central1 --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets update gs://switchboard-susmanth-terraform --versioning
```

## 4. Create the base part

Terraform first shows what it will create and waits for a yes:

```bash
terraform -chdir=infra/base init
terraform -chdir=infra/base apply
```

If it says that an API has not been used before or is disabled, wait a minute and run apply again.
New APIs need a moment.

## 5. Tell GitHub the project number

Apply ends by printing `project_number`. In the GitHub repository, open Settings, Secrets and
variables, Actions, Variables, and add a repository variable named `GCP_PROJECT_NUMBER` with it. It
is not a secret. No secret is stored in GitHub at all.

## 6. Deploy

In the Actions tab, open Deploy and click Run workflow on `main`. It does four things in order, and
stops at the first one that fails:

1. The linter, the tests and the Terraform checks.
2. The eval gate: five dev questions through all three agents, with real calls. At least four must
   be correct. It stops itself at one dollar.
3. It builds the image, pushes it and applies `infra/services`.
4. It asks the deployed planner one question.

## 7. Ask it something

Only the project owner and the deploy workflow may call the planner:

```bash
export PLANNER_URL=https://planner-$(gcloud projects describe switchboard-susmanth --format='value(projectNumber)').us-central1.run.app
curl -s $PLANNER_URL/ask -H "Authorization: Bearer $(gcloud auth print-identity-token)" -d '{"question": "Which corpus has the most distinct words?", "datasets": ["bigquery-public-data.samples"]}'
```

The reply has a `trace_id`. Paste it in the
[Trace Explorer](https://console.cloud.google.com/traces/explorer?project=switchboard-susmanth) to
see the whole question as one tree. The run is also a row in the log table:

```bash
bq query --use_legacy_sql=false 'SELECT asked_at, question, latency_seconds, model_usd, verifier_retries, error FROM switchboard_logs.runs ORDER BY asked_at DESC LIMIT 10'
```

## 8. Tear down

The Teardown workflow deletes the three services every night at 06:00 UTC. To do it sooner, run it
by hand from the Actions tab. Deploy brings them back.

GitHub pauses scheduled workflows in a public repository after 60 days without a commit.

## 9. When the project is over

Teardown leaves the base part, which costs close to nothing while idle, so Deploy still works for a
demo. To remove everything for good, delete the whole Google Cloud project. That takes the services,
accounts, images, logs, the state bucket and all permissions with it:

```bash
gcloud projects delete switchboard-susmanth
```

Google shuts it down right away and keeps it for 30 days, in case you change your mind. After that
it is gone, and the project id can never be used again.

Then delete the repository variable `GCP_PROJECT_NUMBER` in GitHub. Without it, the nightly Teardown
workflow skips itself instead of failing.
