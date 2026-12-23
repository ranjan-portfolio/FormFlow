output "repository_name" {
  description = "Repository name."
  value       = aws_ecr_repository.app.name
}

output "repository_url" {
  description = "Where deploy.sh pushes the image."
  value       = aws_ecr_repository.app.repository_url
}

output "repository_arn" {
  description = "Used for permissions."
  value       = aws_ecr_repository.app.arn
}
