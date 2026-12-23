output "public_subnet_ids" {
  description = "Public subnets, in zone order."
  value       = [for zone in sort(keys(aws_subnet.public)) : aws_subnet.public[zone].id]
}

output "private_subnet_ids" {
  description = "Private subnets, in zone order."
  value       = [for zone in sort(keys(aws_subnet.private)) : aws_subnet.private[zone].id]
}
