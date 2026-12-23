variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "state_bucket" {
  description = "Bucket name. Must be unique across all of AWS."
  type        = string
}
