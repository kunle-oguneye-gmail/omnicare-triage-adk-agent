output "cloud_run_service_url" {
  description = "HTTPS endpoint for the deployed OmniCare Triage ADK service."
  value       = google_cloud_run_v2_service.omnicare_agent.uri
}

output "runtime_service_account_email" {
  description = "Dedicated least-privilege service account attached to the agent runtime."
  value       = google_service_account.agent_runtime_sa.email
}

output "artifact_registry_repository" {
  description = "Artifact Registry repository path for container builds."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.agent_repo.repository_id}"
}

output "secret_manager_resource_id" {
  description = "Secret Manager resource ID for injecting the Gemini API key."
  value       = google_secret_manager_secret.gemini_api_key.id
}
