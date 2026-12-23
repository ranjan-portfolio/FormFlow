variable "name" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region."
  type        = string
}

variable "deletion_protection" {
  description = "Refuse to delete the tables. Use true once the decisions matter."
  type        = bool
}
