output "mock_api_service_name" {
  description = "ECS service name."
  value       = aws_ecs_service.this.name
}

output "mock_api_url" {
  description = "How the worker reaches it."
  value       = "http://mock-api:8200"
}
