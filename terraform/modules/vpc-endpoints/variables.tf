variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "vpc_id" {
  description = "VPC to add the endpoint to."
  type        = string
}

variable "private_route_table_id" {
  description = "Route table that gets the private routes."
  type        = string
}
