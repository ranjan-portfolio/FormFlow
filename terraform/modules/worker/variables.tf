variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "image" {
  description = "Image to run, with its tag."
  type        = string
}

variable "cluster_arn" {
  description = "ECS cluster."
  type        = string
}

variable "private_subnet_ids" {
  description = "Subnets for the container. It gets no public address."
  type        = list(string)
}

variable "security_group_ids" {
  description = "Service => security group ID."
  type        = map(string)
}

variable "task_role_arns" {
  description = "Service => role the app runs as."
  type        = map(string)
}

variable "execution_role_arns" {
  description = "Service => role ECS uses to start it."
  type        = map(string)
}

variable "log_group_names" {
  description = "Service => log group name."
  type        = map(string)
}

variable "namespace_arn" {
  description = "Names used between services."
  type        = string
}

variable "decisions_table_name" {
  description = "DynamoDB table."
  type        = string
}

variable "mock_api_url" {
  description = "Address of the policy and workitem APIs."
  type        = string
}

variable "worker_secret_arn" {
  description = "Secret that holds the credentials."
  type        = string
}

variable "secret_keys" {
  description = "Which values in the secret the worker gets."
  type        = list(string)
}

variable "worker_settings" {
  description = "Settings that are not secret, with the same names as in .env."
  type        = map(string)
}

variable "poll_seconds" {
  description = "Seconds between mailbox checks."
  type        = number
}
