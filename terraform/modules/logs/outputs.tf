output "log_group_names" {
  description = "Service => log group name."
  value       = { for service, group in aws_cloudwatch_log_group.service : service => group.name }
}

output "log_group_arns" {
  description = "Service => log group ARN."
  value       = { for service, group in aws_cloudwatch_log_group.service : service => group.arn }
}
