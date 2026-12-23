output "cluster_arn" {
  description = "Cluster that runs every service."
  value       = aws_ecs_cluster.this.arn
}

output "cluster_name" {
  description = "Cluster name."
  value       = aws_ecs_cluster.this.name
}

output "namespace_arn" {
  description = "Names used between services."
  value       = aws_service_discovery_http_namespace.this.arn
}
