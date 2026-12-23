# The tables start with local traffic only. The internet-gateway and nat-gateway modules each add
# their own route, because a route cannot exist before the gateway it points to.
resource "aws_route_table" "public" {
  vpc_id = var.vpc_id

  tags = { Name = "${var.name}-public" }
}

resource "aws_route_table" "private" {
  vpc_id = var.vpc_id

  tags = { Name = "${var.name}-private" }
}

resource "aws_route_table_association" "public" {
  for_each = toset(var.public_subnet_ids)

  subnet_id      = each.value
  route_table_id = aws_route_table.public.id
}

resource "aws_route_table_association" "private" {
  for_each = toset(var.private_subnet_ids)

  subnet_id      = each.value
  route_table_id = aws_route_table.private.id
}
