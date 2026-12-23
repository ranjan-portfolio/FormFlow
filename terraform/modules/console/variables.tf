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

variable "decisions_table_name" {
  description = "DynamoDB table."
  type        = string
}

variable "console_target_group_arn" {
  description = "Where the load balancer looks for the console."
  type        = string
}
