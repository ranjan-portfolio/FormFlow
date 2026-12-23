terraform {
  required_version = ">= 1.10"

  backend "local" {} # This bucket cannot hold its own state.

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = var.name
      Module    = "state-bucket"
      ManagedBy = "terraform"
    }
  }
}
