variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "vpc_id" {
  description = "VPC to create the subnets in."
  type        = string
}

variable "public_subnets" {
  description = "Availability zone => address range. The load balancer needs two zones."
  type        = map(string)
}

variable "private_subnets" {
  description = "Availability zone => address range."
  type        = map(string)
}
