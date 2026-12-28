output "project_number" {
  description = "Save this in GitHub as the repository variable GCP_PROJECT_NUMBER."
  value       = data.google_project.this.number
}
