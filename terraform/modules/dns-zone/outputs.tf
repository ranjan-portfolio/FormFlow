output "zone_id" {
  description = "Hosted zone ID."
  value       = aws_route53_zone.this.zone_id
}

output "domain" {
  description = "Address of the console."
  value       = aws_route53_zone.this.name
}

output "name_servers" {
  description = "Add these as NS records where the parent domain is managed."
  value       = aws_route53_zone.this.name_servers
}
