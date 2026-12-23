variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "decisions_table_arn" {
  description = "Table the worker and console use."
  type        = string
}

variable "workitems_table_arn" {
  description = "Table the mock API uses."
  type        = string
}

variable "repository_arn" {
  description = "Image repository."
  type        = string
}

variable "worker_secret_arn" {
  description = "Secret that only the worker may use."
  type        = string
}

variable "log_group_arns" {
  description = "Service => log group ARN."
  type        = map(string)
}

variable "bedrock_model_ids" {
  description = "Bedrock models the worker may call. Empty means none."
  type        = list(string)
}
