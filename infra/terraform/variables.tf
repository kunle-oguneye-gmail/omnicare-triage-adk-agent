variable "project_id" {
  type        = string
  description = "Target Google Cloud project ID."
}

variable "region" {
  type        = string
  default     = "us-central1"
  description = "Google Cloud region for Cloud Run, Artifact Registry, and Vertex AI."
}

variable "service_name" {
  type        = string
  default     = "omnicare-triage-agent"
  description = "Name prefix for Cloud Run service, service account, and container repository."
}

variable "gemini_api_key_secret_id" {
  type        = string
  default     = "omnicare-gemini-api-key"
  description = "Google Cloud Secret Manager secret ID holding the Gemini API key."
}

variable "use_vertex_ai" {
  type        = bool
  default     = true
  description = "Set true to route Gemini calls through Vertex AI; false for Gemini API key mode."
}

variable "container_image" {
  type        = string
  description = "Fully qualified Artifact Registry image URI for the OmniCare ADK service."
}
