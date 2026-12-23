# Gateway endpoints are free. They keep DynamoDB and ECR image traffic off the internet and off the
# NAT gateway, which charges for each GB.
resource "aws_vpc_endpoint" "gateway" {
  for_each = toset(["dynamodb", "s3"])

  vpc_id            = var.vpc_id
  service_name      = "com.amazonaws.${var.region}.${each.key}"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [var.private_route_table_id]

  tags = { Name = "${var.name}-${each.key}" }
}
