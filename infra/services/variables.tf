variable "project_id" {
  type    = string
  default = "switchboard-susmanth"
}

variable "project_number" {
  description = "infra/base prints it."
  type        = string
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "image" {
  description = "The Docker image to run. All containers use the same one."
  type        = string
}
