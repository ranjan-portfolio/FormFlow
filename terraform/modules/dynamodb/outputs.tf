output "decisions_table_name" {
  description = "Table with decisions, triage, usage and bookmarks."
  value       = aws_dynamodb_table.decisions.name
}

output "decisions_table_arn" {
  description = "Used for permissions."
  value       = aws_dynamodb_table.decisions.arn
}

output "workitems_table_arn" {
  description = "Used for permissions."
  value       = aws_dynamodb_table.mock_workitems.arn
}
