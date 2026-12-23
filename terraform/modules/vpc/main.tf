resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = { Name = var.name }
}

# The default security group allows traffic. Taking it over with no rules closes it.
resource "aws_default_security_group" "closed" {
  vpc_id = aws_vpc.this.id
}
