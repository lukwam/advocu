output "service_url" {
  description = "Cloud Run service URL reported by Google Cloud."
  value       = google_cloud_run_v2_service.advocu_mcp.uri
}

output "effective_base_url" {
  description = "Canonical base URL configured in ADVOCU_MCP_BASE_URL."
  value       = local.effective_base_url
}

output "google_oauth_redirect_uri" {
  description = "Authorized redirect URI to register in your Google OAuth 2.0 Web client."
  value       = "${local.effective_base_url}/oauth/google/callback"
}

output "mcp_connector_url" {
  description = "Streamable HTTP MCP endpoint URL to add in claude.ai, Claude mobile, or Claude Code."
  value       = "${local.effective_base_url}/mcp"
}

output "artifact_registry_repository" {
  description = "Artifact Registry Docker repository URL for pushing advocu-mcp images."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.advocu_mcp.repository_id}"
}

output "service_account_email" {
  description = "Dedicated least-privilege Cloud Run runtime service account."
  value       = google_service_account.runtime.email
}
