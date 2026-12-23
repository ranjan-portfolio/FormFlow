variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "vpc_id" {
  description = "VPC the route tables belong to."
  type        = string
}

variable "public_subnet_ids" {
  description = "Subnets that use the public route table."
  type        = list(string)
}

variable "private_subnet_ids" {
  description = "Subnets that use the private route table."
  type        = list(string)
}
