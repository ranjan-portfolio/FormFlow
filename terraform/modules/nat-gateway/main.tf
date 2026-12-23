# One NAT gateway keeps the proof of concept cheap. If its zone fails, outbound traffic stops.
resource "aws_nat_gateway" "this" {
  allocation_id = var.eip_allocation_id
  subnet_id     = var.public_subnet_ids[0]

  tags = { Name = var.name }
}

resource "aws_route" "private_outbound" {
  route_table_id         = var.private_route_table_id
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.this.id
}
