# The part that gets torn down at the end of the day: one Cloud Run service per agent, and who can
# call whom. The deploy workflow applies it. infra/base has to exist first.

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
    prefix = "services"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  # Cloud Run builds every address like this, so the agents can know each other's address before
  # any of them exists. The SQL agent and the verifier also put their own on their agent card.
  urls = {
    for name in ["planner", "sql-agent", "verifier"] :
    name => "https://${name}-${var.project_number}.${var.region}.run.app"
  }

  env = {
    GOOGLE_CLOUD_PROJECT  = var.project_id
    GOOGLE_CLOUD_LOCATION = "global" # where Gemini runs
    SQL_AGENT_URL         = local.urls["sql-agent"]
    VERIFIER_URL          = local.urls["verifier"]
    # Keep questions and answers out of the traces, and turn off the A2A library's own spans,
    # which are many and say little.
    ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS = "false"
    OTEL_INSTRUMENTATION_A2A_SDK_ENABLED = "false"
  }
}

resource "google_cloud_run_v2_service" "planner" {
  name                = "planner"
  location            = var.region
  deletion_protection = false

  template {
    service_account = "switchboard-planner@${var.project_id}.iam.gserviceaccount.com"
    timeout         = "900s" # a question with two retries can take minutes
    scaling {
      max_instance_count = 1 # a cap on cost
    }
    containers {
      image = var.image
      args  = ["python", "-m", "switchboard.planner_server"]
      resources {
        limits = { cpu = "1", memory = "1Gi" }
        # Keep the CPU on after the answer is sent, or the last spans of a trace get stuck.
        cpu_idle = false
      }
      dynamic "env" {
        for_each = merge(local.env, {
          RUN_LOG_TABLE = "${var.project_id}.switchboard_logs.runs"
        })
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }
}

resource "google_cloud_run_v2_service" "sql_agent" {
  name                = "sql-agent"
  location            = var.region
  deletion_protection = false

  template {
    service_account = "switchboard-sql-agent@${var.project_id}.iam.gserviceaccount.com"
    timeout         = "600s"
    scaling {
      max_instance_count = 1
    }
    containers {
      name  = "sql-agent"
      image = var.image
      args  = ["python", "-m", "switchboard.sql_agent_server"]
      # The agent asks Toolbox for its tools when it starts, so Toolbox has to be up first.
      depends_on = ["toolbox"]
      ports {
        container_port = 8080
      }
      resources {
        limits   = { cpu = "1", memory = "1Gi" }
        cpu_idle = false
      }
      dynamic "env" {
        for_each = local.env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
    # MCP Toolbox is a tool of this agent and not an agent, so it runs next to it in the same
    # service. Only the SQL agent can reach it, over localhost.
    containers {
      name  = "toolbox"
      image = var.image
      args = [
        "toolbox-server", "--config=tools.yaml",
        "--address=0.0.0.0", "--port=5050", "--allowed-hosts=127.0.0.1:5050",
      ]
      resources {
        limits   = { cpu = "1", memory = "512Mi" }
        cpu_idle = false
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      startup_probe {
        tcp_socket {
          port = 5050
        }
        period_seconds    = 2
        failure_threshold = 30
      }
    }
  }
}

resource "google_cloud_run_v2_service" "verifier" {
  name                = "verifier"
  location            = var.region
  deletion_protection = false

  template {
    service_account = "switchboard-verifier@${var.project_id}.iam.gserviceaccount.com"
    timeout         = "600s"
    scaling {
      max_instance_count = 1
    }
    containers {
      image = var.image
      args  = ["python", "-m", "switchboard.verifier"]
      resources {
        limits   = { cpu = "1", memory = "1Gi" }
        cpu_idle = false
      }
      dynamic "env" {
        for_each = local.env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }
}

# A new service refuses everyone except the project owner. These are the only calls allowed.
locals {
  planner = "serviceAccount:switchboard-planner@${var.project_id}.iam.gserviceaccount.com"
  deploy  = "serviceAccount:switchboard-deploy@${var.project_id}.iam.gserviceaccount.com"

  allowed_calls = {
    "planner to sql-agent"   = { service = google_cloud_run_v2_service.sql_agent.name, caller = local.planner }
    "planner to verifier"    = { service = google_cloud_run_v2_service.verifier.name, caller = local.planner }
    "deploy test to planner" = { service = google_cloud_run_v2_service.planner.name, caller = local.deploy }
  }
}

resource "google_cloud_run_v2_service_iam_member" "calls" {
  for_each = local.allowed_calls
  name     = each.value.service
  location = var.region
  role     = "roles/run.invoker"
  member   = each.value.caller
}
