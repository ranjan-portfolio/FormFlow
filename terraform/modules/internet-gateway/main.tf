resource "aws_internet_gateway" "this" {
  vpc_id = var.vpc_id

  tags = { Name = var.name }
}

resource "aws_route" "public_internet" {
  route_table_id         = var.public_route_table_id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.this.id
}
