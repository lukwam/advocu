locals {
  required_apis = toset(concat(
    [
      "run.googleapis.com",
      "secretmanager.googleapis.com",
      "artifactregistry.googleapis.com",
      "cloudbuild.googleapis.com",
    ],
    var.enable_firestore_token_store ? ["firestore.googleapis.com"] : []
  ))

  # Secret containers only — secret values are populated out of band with `gcloud secrets versions add`
  # so sensitive tokens and keys never enter Terraform state.
  secret_names = toset([
    "advocu-token",
    "advocu-mcp-signing-key",
    "advocu-mcp-google-client-secret",
  ])

  effective_base_url = (
    trimspace(var.base_url) != ""
    ? trimsuffix(trimspace(var.base_url), "/")
    : "https://${var.service_name}-${data.google_project.current.number}.${var.region}.run.app"
  )
}

data "google_project" "current" {
  project_id = var.project_id
}

resource "google_project_service" "apis" {
  for_each = var.manage_apis ? local.required_apis : toset([])

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_service_account" "runtime" {
  project      = var.project_id
  account_id   = "${var.service_name}-sa"
  display_name = "Advocu MCP Cloud Run Runtime"
}

resource "google_artifact_registry_repository" "advocu_mcp" {
  project       = var.project_id
  location      = var.region
  repository_id = var.artifact_registry_repository_id
  description   = "Container images for advocu-mcp"
  format        = "DOCKER"

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret" "secrets" {
  for_each = local.secret_names

  project   = var.project_id
  secret_id = each.value

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "runtime_accessor" {
  for_each = google_secret_manager_secret.secrets

  project   = var.project_id
  secret_id = each.value.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_project_iam_member" "runtime_firestore_user" {
  count = var.enable_firestore_token_store ? 1 : 0

  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.runtime.email}"

  depends_on = [google_project_service.apis]
}

resource "google_firestore_database" "token_store" {
  count = var.enable_firestore_token_store && var.create_firestore_database ? 1 : 0

  project     = var.project_id
  name        = var.firestore_database
  location_id = trimspace(var.firestore_location) != "" ? trimspace(var.firestore_location) : var.region
  type        = "FIRESTORE_NATIVE"

  depends_on = [google_project_service.apis]
}

resource "google_firestore_field" "refresh_families_ttl" {
  count = var.enable_firestore_token_store ? 1 : 0

  project    = var.project_id
  database   = var.firestore_database
  collection = var.firestore_collection
  field      = "expireAt"

  ttl_config {}

  depends_on = [
    google_project_service.apis,
    google_firestore_database.token_store,
  ]
}

resource "google_cloud_run_v2_service" "advocu_mcp" {
  project              = var.project_id
  name                 = var.service_name
  location             = var.region
  ingress              = "INGRESS_TRAFFIC_ALL"
  invoker_iam_disabled = var.disable_invoker_iam_check
  deletion_protection  = var.deletion_protection

  template {
    service_account = google_service_account.runtime.email

    scaling {
      min_instance_count = 0
      # Keep max_instance_count = 1 so the in-process 30 req/min Advocu rate limiter stays accurate.
      max_instance_count = 1
    }

    containers {
      image = var.image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle          = true
        startup_cpu_boost = true
      }

      env {
        name  = "ADVOCU_MCP_BASE_URL"
        value = local.effective_base_url
      }

      env {
        name  = "ADVOCU_MCP_ALLOWED_EMAILS"
        value = join(",", var.allowed_emails)
      }

      dynamic "env" {
        for_each = length(var.allowed_subs) > 0 ? [1] : []
        content {
          name  = "ADVOCU_MCP_ALLOWED_SUBS"
          value = join(",", var.allowed_subs)
        }
      }

      env {
        name  = "ADVOCU_MCP_MAX_SESSION_DAYS"
        value = tostring(var.max_session_days)
      }

      env {
        name  = "ADVOCU_MCP_GOOGLE_CLIENT_ID"
        value = var.google_client_id
      }

      env {
        name  = "ADVOCU_COMMUNITY"
        value = var.community
      }

      env {
        name  = "ADVOCU_MCP_CIMD"
        value = tostring(var.enable_cimd)
      }

      env {
        name  = "ADVOCU_MCP_DCR"
        value = tostring(var.enable_dcr)
      }

      dynamic "env" {
        for_each = length(var.cimd_allowed_hosts) > 0 ? [1] : []
        content {
          name  = "ADVOCU_MCP_CIMD_ALLOWED_HOSTS"
          value = join(",", var.cimd_allowed_hosts)
        }
      }

      dynamic "env" {
        for_each = length(var.allowed_redirect_uris) > 0 ? [1] : []
        content {
          name  = "ADVOCU_MCP_ALLOWED_REDIRECT_URIS"
          value = join(",", var.allowed_redirect_uris)
        }
      }

      dynamic "env" {
        for_each = length(var.extra_redirect_prefixes) > 0 ? [1] : []
        content {
          name  = "ADVOCU_MCP_EXTRA_REDIRECT_PREFIXES"
          value = join(",", var.extra_redirect_prefixes)
        }
      }

      dynamic "env" {
        for_each = var.enable_firestore_token_store ? [
          { name = "ADVOCU_MCP_REFRESH_STORE", value = "firestore" },
          { name = "ADVOCU_MCP_FIRESTORE_PROJECT", value = var.project_id },
          { name = "ADVOCU_MCP_FIRESTORE_DATABASE", value = var.firestore_database },
          { name = "ADVOCU_MCP_FIRESTORE_COLLECTION", value = var.firestore_collection },
        ] : []
        content {
          name  = env.value.name
          value = env.value.value
        }
      }

      env {
        name = "ADVOCU_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["advocu-token"].secret_id
            version = "latest"
          }
        }
      }

      env {
        name = "ADVOCU_MCP_SIGNING_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["advocu-mcp-signing-key"].secret_id
            version = "latest"
          }
        }
      }

      env {
        name = "ADVOCU_MCP_GOOGLE_CLIENT_SECRET"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["advocu-mcp-google-client-secret"].secret_id
            version = "latest"
          }
        }
      }

      startup_probe {
        initial_delay_seconds = 1
        period_seconds        = 3
        timeout_seconds       = 2
        failure_threshold     = 10
        http_get {
          path = "/health"
          port = 8080
        }
      }

      liveness_probe {
        period_seconds    = 30
        timeout_seconds   = 5
        failure_threshold = 3
        http_get {
          path = "/health"
          port = 8080
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = var.enable_cimd || var.enable_dcr
      error_message = "At least one of enable_cimd or enable_dcr must be true."
    }
  }

  depends_on = [
    google_project_service.apis,
    google_secret_manager_secret_iam_member.runtime_accessor,
    google_project_iam_member.runtime_firestore_user,
    google_firestore_database.token_store,
  ]
}

# Remote MCP clients can't send Google ID tokens to Cloud Run IAM;
# advocu-mcp does its own sign-in, allowlist and consent before issuing tokens.
# Omitted when var.disable_invoker_iam_check = true (uses invoker_iam_disabled instead of allUsers).
resource "google_cloud_run_v2_service_iam_member" "public_invoker" {
  count = var.disable_invoker_iam_check ? 0 : 1

  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.advocu_mcp.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}
