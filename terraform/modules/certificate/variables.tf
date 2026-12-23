variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "domain" {
  description = "Name on the certificate."
  type        = string
}

variable "zone_id" {
  description = "Zone that proves who owns the name."
  type        = string
}
