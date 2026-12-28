# Each agent runs as its own service account and can only do its own job.

locals {
  agents = toset(["planner", "sql-agent", "verifier"])

  # What every agent needs: call Gemini, send traces, and use the project's API quota for both.
  shared_roles = [
    "roles/aiplatform.user",
    "roles/telemetry.tracesWriter",
    "roles/serviceusage.serviceUsageConsumer",
  ]
}

resource "google_service_account" "agents" {
  for_each     = local.agents
  account_id   = "switchboard-${each.key}"
  display_name = "Switchboard ${each.key} on Cloud Run"
}

# setproduct pairs every agent with every role.
resource "google_project_iam_member" "shared" {
  for_each = {
    for pair in setproduct(local.agents, local.shared_roles) :
    "${pair[0]} ${pair[1]}" => { agent = pair[0], role = pair[1] }
  }
  project = var.project_id
  role    = each.value.role
  member  = google_service_account.agents[each.value.agent].member
}

# Only the SQL agent can start queries. It has no role on any dataset, so it can read public data
# and nothing else, and it cannot write anywhere.
resource "google_project_iam_member" "sql_agent_queries" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.agents["sql-agent"].member
}

# The planner adds rows to the log table. This role is on that one table only.
resource "google_bigquery_table_iam_member" "planner_log" {
  dataset_id = google_bigquery_table.runs.dataset_id
  table_id   = google_bigquery_table.runs.table_id
  role       = "roles/bigquery.dataEditor"
  member     = google_service_account.agents["planner"].member
}
