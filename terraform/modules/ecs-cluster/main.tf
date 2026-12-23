resource "aws_ecs_cluster" "this" {
  name = var.name

  setting {
    name  = "containerInsights"
    value = "disabled" # It is charged for. Turn it on when the volume grows.
  }
}

# Lets the worker reach the mock API by name.
resource "aws_service_discovery_http_namespace" "this" {
  name = var.name
}
