output "security_group_ids" {
  description = "Service => security group ID."
  value       = { for service, group in aws_security_group.this : service => group.id }
}
