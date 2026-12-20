terraform {
  required_version = ">= 1.6.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.8.0, < 7.0.0"
    }
  }

  # For ongoing use, store state in a private GCS bucket in your project:
  # backend "gcs" {
  #   bucket = "your-terraform-state-bucket"
  #   prefix = "advocu-mcp"
  # }
}

provider "google" {
  project = var.project_id
  region  = var.region
}
