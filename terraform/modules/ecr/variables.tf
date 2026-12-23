variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "force_delete" {
  description = "Let deploy.sh down delete the repository while it still holds images."
  type        = bool
}
