variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "vpc_id" {
  description = "VPC of the console."
  type        = string
}

variable "public_subnet_ids" {
  description = "Two subnets in different zones."
  type        = list(string)
}

variable "security_group_ids" {
  description = "Service => security group ID."
  type        = map(string)
}

variable "certificate_arn" {
  description = "Certificate for HTTPS."
  type        = string
}

variable "zone_id" {
  description = "Zone for the console's address."
  type        = string
}

variable "domain" {
  description = "Address of the console."
  type        = string
}

variable "entra_tenant_id" {
  description = "Entra ID tenant whose staff may sign in."
  type        = string
}

variable "entra_client_id" {
  description = "Entra ID app registration for console sign-in."
  type        = string
}

variable "entra_client_secret" {
  description = "Secret of that app registration. AWS needs it in the listener, so it is also in this module's state file."
  type        = string
  sensitive   = true
}
