terraform {
  required_version = ">= 1.10"

  backend "s3" {} # deploy.sh gives each module its own state file.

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
      Module    = "internet-gateway"
      ManagedBy = "terraform"
    }
  }
}
