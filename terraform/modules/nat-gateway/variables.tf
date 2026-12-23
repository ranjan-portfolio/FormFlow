variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "public_subnet_ids" {
  description = "The NAT gateway goes in the first one."
  type        = list(string)
}

variable "eip_allocation_id" {
  description = "Elastic IP for the NAT gateway."
  type        = string
}

variable "private_route_table_id" {
  description = "Route table that gets the outbound route."
  type        = string
}
