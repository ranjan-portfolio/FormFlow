output "vpc_endpoint_ids" {
  description = "Service => endpoint ID."
  value       = { for service, endpoint in aws_vpc_endpoint.gateway : service => endpoint.id }
}
