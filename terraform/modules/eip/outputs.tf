output "eip_allocation_id" {
  description = "Used by the NAT gateway."
  value       = aws_eip.nat.allocation_id
}

output "outbound_ip" {
  description = "The address FormFlow calls other systems from. Give it to anyone who needs to allow it."
  value       = aws_eip.nat.public_ip
}
