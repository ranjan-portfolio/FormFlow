variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "vpc_id" {
  description = "VPC the security groups belong to."
  type        = string
}

variable "allowed_cidrs" {
  description = "Addresses that may open the console, such as [\"203.0.113.7/32\"]."
  type        = list(string)
}
