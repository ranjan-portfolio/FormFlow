output "worker_service_name" {
  description = "ECS service name."
  value       = aws_ecs_service.this.name
}
