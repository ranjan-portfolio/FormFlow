variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "domain" {
  description = "Address of the console, such as formflow.example.com."
  type        = string
}
