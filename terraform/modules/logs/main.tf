resource "aws_cloudwatch_log_group" "service" {
  for_each = toset(["worker", "console", "mock-api"])

  name              = "/${var.name}/${each.key}"
  retention_in_days = var.log_retention_days
}
