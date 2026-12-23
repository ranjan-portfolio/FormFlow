locals {
  descriptions = {
    load-balancer = "Accepts staff browsers"
    console       = "Accepts the load balancer only"
    worker        = "Accepts nothing"
    mock-api      = "Accepts the worker only"
  }

  # Everything not listed here is blocked.
  between_services = {
    load-balancer-to-console = { from = "load-balancer", to = "console", port = 8100 }
    worker-to-mock-api       = { from = "worker", to = "mock-api", port = 8200 }
  }

  to_internet = {
    load-balancer-sign-in = { from = "load-balancer", port = 443 } # Checks each sign-in with Entra ID.
    console-aws           = { from = "console", port = 443 }
    mock-api-aws          = { from = "mock-api", port = 443 }
    worker-https          = { from = "worker", port = 443 } # AWS, Microsoft Graph, models, LangSmith.
    worker-imap           = { from = "worker", port = 993 } # Reads an IMAP mailbox.
    worker-smtp           = { from = "worker", port = 465 } # Forwards low-confidence emails.
  }
}

resource "aws_security_group" "this" {
  for_each = local.descriptions

  name        = "${var.name}-${each.key}"
  description = each.value
  vpc_id      = var.vpc_id

  tags = { Name = "${var.name}-${each.key}" }

  lifecycle {
    create_before_destroy = true
  }
}

# Port 80 only redirects to 443.
resource "aws_vpc_security_group_ingress_rule" "staff" {
  for_each = { for pair in setproduct(var.allowed_cidrs, [80, 443]) : "${pair[0]}-${pair[1]}" => pair }

  security_group_id = aws_security_group.this["load-balancer"].id
  description       = "Staff browsers"
  cidr_ipv4         = each.value[0]
  from_port         = each.value[1]
  to_port           = each.value[1]
  ip_protocol       = "tcp"
}

resource "aws_vpc_security_group_egress_rule" "between_services" {
  for_each = local.between_services

  security_group_id            = aws_security_group.this[each.value.from].id
  referenced_security_group_id = aws_security_group.this[each.value.to].id
  description                  = each.key
  from_port                    = each.value.port
  to_port                      = each.value.port
  ip_protocol                  = "tcp"
}

resource "aws_vpc_security_group_ingress_rule" "between_services" {
  for_each = local.between_services

  security_group_id            = aws_security_group.this[each.value.to].id
  referenced_security_group_id = aws_security_group.this[each.value.from].id
  description                  = each.key
  from_port                    = each.value.port
  to_port                      = each.value.port
  ip_protocol                  = "tcp"
}

resource "aws_vpc_security_group_egress_rule" "to_internet" {
  for_each = local.to_internet

  security_group_id = aws_security_group.this[each.value.from].id
  description       = each.key
  cidr_ipv4         = "0.0.0.0/0"
  from_port         = each.value.port
  to_port           = each.value.port
  ip_protocol       = "tcp"
}
