# The part that stays: identities, permissions, the image registry and the log table.
# It costs close to nothing while idle. Susmanth applies it from a laptop, as the project owner.
# The Cloud Run services are in infra/services, so they can be torn down every night on their own.

terraform {
  required_version = ">= 1.9"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
  backend "gcs" {
    bucket = "switchboard-susmanth-terraform"
    prefix = "base"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

data "google_project" "this" {}

resource "google_project_service" "apis" {
  for_each = toset([
    "artifactregistry.googleapis.com",
    "cloudtrace.googleapis.com",
    "iam.googleapis.com",
    "run.googleapis.com",
    "sts.googleapis.com",
    "telemetry.googleapis.com",
  ])
  service            = each.key
  disable_on_destroy = false
}

# Docker images. Old ones are deleted, because storage is billed.
resource "google_artifact_registry_repository" "images" {
  repository_id = "switchboard"
  location      = var.region
  format        = "DOCKER"

  cleanup_policies {
    id     = "keep-newest"
    action = "KEEP"
    most_recent_versions {
      keep_count = 3
    }
  }
  cleanup_policies {
    id     = "delete-the-rest"
    action = "DELETE"
    condition {
      older_than = "86400s" # one day
    }
  }

  depends_on = [google_project_service.apis]
}

# One row for every question that the deployed planner gets.
resource "google_bigquery_dataset" "logs" {
  dataset_id = "switchboard_logs"
  location   = "US"
}

resource "google_bigquery_table" "runs" {
  dataset_id          = google_bigquery_dataset.logs.dataset_id
  table_id            = "runs"
  schema              = file("${path.module}/runs_schema.json")
  deletion_protection = false

  time_partitioning {
    type  = "DAY"
    field = "asked_at"
  }
}
