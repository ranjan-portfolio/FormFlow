variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "log_retention_days" {
  description = "Days to keep the logs."
  type        = number
}
