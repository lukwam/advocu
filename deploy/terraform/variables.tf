variable "project_id" {
  description = "Google Cloud project ID that hosts your personal advocu-mcp deployment."
  type        = string
}

variable "region" {
  description = "Google Cloud region for Cloud Run and Artifact Registry."
  type        = string
  default     = "us-central1"
}

variable "service_name" {
  description = "Cloud Run service name (also used to name the runtime service account)."
  type        = string
  default     = "advocu-mcp"
}

variable "artifact_registry_repository_id" {
  description = "Artifact Registry Docker repository ID for advocu-mcp images."
  type        = string
  default     = "advocu-mcp"
}

variable "image" {
  description = "Full container image URI to deploy (for example: us-central1-docker.pkg.dev/<project>/advocu-mcp/advocu-mcp:latest)."
  type        = string
}

variable "allowed_emails" {
  description = "List of verified Google email addresses permitted to sign in to this single-owner MCP server."
  type        = list(string)

  validation {
    condition     = length(var.allowed_emails) > 0
    error_message = "At least one Google email address must be specified in allowed_emails."
  }
}

variable "allowed_subs" {
  description = "Optional list of Google account IDs (ID token sub claims) pinned in addition to allowed_emails."
  type        = list(string)
  default     = []
}

variable "max_session_days" {
  description = "Maximum stateless session lifetime in days before requiring a fresh Google sign-in (defaults to 90)."
  type        = number
  default     = 90

  validation {
    condition     = var.max_session_days >= 1 && floor(var.max_session_days) == var.max_session_days
    error_message = "max_session_days must be a positive integer."
  }
}

variable "google_client_id" {
  description = "Google OAuth 2.0 Web application Client ID created manually in Google Cloud Console."
  type        = string
}

variable "base_url" {
  description = "Optional custom https:// base URL for the service. When empty, defaults to Cloud Run's deterministic https://<service>-<project-number>.<region>.run.app URL."
  type        = string
  default     = ""

  validation {
    condition     = var.base_url == "" || can(regex("^https://", var.base_url))
    error_message = "base_url must be empty or start with https://."
  }
}

variable "community" {
  description = "Advocu community slug (defaults to 'gde')."
  type        = string
  default     = "gde"
}

variable "allowed_redirect_uris" {
  description = "Optional list of exact HTTPS OAuth redirect URIs allowed during dynamic client registration (recommended for per-user relay callbacks such as the Gemini app)."
  type        = list(string)
  default     = []
}

variable "extra_redirect_prefixes" {
  description = "Optional extra HTTPS OAuth redirect URI prefixes (matched on path boundaries) allowed during dynamic client registration and CIMD authorization."
  type        = list(string)
  default     = []
}

variable "enable_cimd" {
  description = "Enable Client ID Metadata Documents (ADVOCU_MCP_CIMD). At least one of enable_cimd or enable_dcr must be true."
  type        = bool
  default     = true
}

variable "enable_dcr" {
  description = "Enable Dynamic Client Registration on POST /register (ADVOCU_MCP_DCR). Disable only once all of your MCP clients support CIMD."
  type        = bool
  default     = true
}

variable "cimd_allowed_hosts" {
  description = "Optional list of exact hostnames allowed for CIMD client ID URLs (ADVOCU_MCP_CIMD_ALLOWED_HOSTS). When empty, any public host passing SSRF checks is permitted."
  type        = list(string)
  default     = []
}

variable "manage_apis" {
  description = "Whether Terraform should enable the required Google Cloud APIs (Cloud Run, Secret Manager, Artifact Registry, Cloud Build)."
  type        = bool
  default     = true
}

variable "deletion_protection" {
  description = "Set to true to prevent accidental Terraform destruction of the Cloud Run service."
  type        = bool
  default     = false
}

variable "disable_invoker_iam_check" {
  description = "Set to true to disable Cloud Run's invoker IAM check (invoker_iam_disabled = true) instead of creating an allUsers roles/run.invoker binding. Useful when Domain Restricted Sharing blocks allUsers."
  type        = bool
  default     = false
}

variable "enable_firestore_token_store" {
  description = "Set to true to persist rotating public-client refresh token families in Cloud Firestore (requires a Firestore Native database in the project)."
  type        = bool
  default     = false
}

variable "firestore_database" {
  description = "Cloud Firestore database ID used when enable_firestore_token_store is true."
  type        = string
  default     = "(default)"
}

variable "firestore_collection" {
  description = "Cloud Firestore collection name for public-client refresh token families when enable_firestore_token_store is true."
  type        = string
  default     = "advocu_refresh_families"
}

variable "create_firestore_database" {
  description = "Set to true to have Terraform create the Cloud Firestore Native database when enable_firestore_token_store is true. Leave false if your project already has a Firestore database."
  type        = bool
  default     = false
}

variable "firestore_location" {
  description = "Optional Cloud Firestore database location when create_firestore_database is true (defaults to var.region)."
  type        = string
  default     = ""
}
