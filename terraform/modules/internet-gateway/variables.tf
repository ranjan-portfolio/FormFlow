variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "vpc_id" {
  description = "VPC to connect to the internet."
  type        = string
}

variable "public_route_table_id" {
  description = "Route table that gets the route to the internet."
  type        = string
}
