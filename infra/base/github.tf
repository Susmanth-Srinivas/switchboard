# Lets GitHub Actions sign in without a stored key. GitHub gives each workflow run a signed token
# that says which repository and branch it belongs to. Google checks it and hands back a login
# that ends within the hour. This is Workload Identity Federation.

resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  depends_on                = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"

  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.repository_id" = "assertion.repository_id"
  }
  # Every GitHub user gets tokens from the same issuer, so this line is what keeps others out.
  # The id is used because a deleted repository's name can be taken by someone else.
  attribute_condition = "assertion.repository_id == '${var.github_repository_id}' && assertion.ref == 'refs/heads/main'"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

locals {
  github_main = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository_id/${var.github_repository_id}"
}

# The eval gate runs as the read only account from docs/setup.md, the same one as on a laptop.
data "google_service_account" "evals" {
  account_id = "switchboard-agent"
}

resource "google_service_account_iam_member" "github_evals" {
  service_account_id = data.google_service_account.evals.name
  role               = "roles/iam.workloadIdentityUser"
  member             = local.github_main
}

# Deploying needs more rights, so it has an account of its own that no agent ever uses.
resource "google_service_account" "deploy" {
  account_id   = "switchboard-deploy"
  display_name = "Switchboard deploys from GitHub Actions"
}

resource "google_service_account_iam_member" "github_deploy" {
  service_account_id = google_service_account.deploy.name
  role               = "roles/iam.workloadIdentityUser"
  member             = local.github_main
}

# Create and delete Cloud Run services, and set who can call them.
resource "google_project_iam_member" "deploy_run" {
  project = var.project_id
  role    = "roles/run.admin"
  member  = google_service_account.deploy.member
}

# Start services as the three agents, and as nobody else.
resource "google_service_account_iam_member" "deploy_as_agent" {
  for_each           = local.agents
  service_account_id = google_service_account.agents[each.key].name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.deploy.member
}

resource "google_artifact_registry_repository_iam_member" "deploy_images" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.deploy.member
}

# Terraform keeps its notes on what it made, the state, in this bucket.
resource "google_storage_bucket_iam_member" "deploy_state" {
  bucket = "switchboard-susmanth-terraform"
  role   = "roles/storage.objectAdmin"
  member = google_service_account.deploy.member
}
