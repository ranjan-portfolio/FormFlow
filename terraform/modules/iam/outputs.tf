output "task_role_arns" {
  description = "Service => role the app runs as."
  value       = { for service, role in aws_iam_role.task : service => role.arn }
}

output "execution_role_arns" {
  description = "Service => role ECS uses to start it."
  value       = { for service, role in aws_iam_role.execution : service => role.arn }
}
