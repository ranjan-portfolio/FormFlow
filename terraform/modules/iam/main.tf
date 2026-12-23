locals {
  services = toset(["worker", "console", "mock-api"])

  # DescribeTable: the app checks at start that its table exists.
  use_table = ["dynamodb:DescribeTable", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query"]

  decisions_statement = {
    Sid      = "Decisions"
    Effect   = "Allow"
    Action   = local.use_table
    Resource = [var.decisions_table_arn, "${var.decisions_table_arn}/index/*"]
  }

  bedrock_statement = {
    Sid      = "Models"
    Effect   = "Allow"
    Action   = ["bedrock:InvokeModel"]
    Resource = [for id in var.bedrock_model_ids : "arn:aws:bedrock:${var.region}::foundation-model/${id}"]
  }

  # What the code inside each container may do.
  task_statements = {
    worker  = concat([local.decisions_statement], length(var.bedrock_model_ids) > 0 ? [local.bedrock_statement] : [])
    console = [local.decisions_statement]
    mock-api = [{
      Sid      = "Workitems"
      Effect   = "Allow"
      Action   = ["dynamodb:DescribeTable", "dynamodb:PutItem"]
      Resource = [var.workitems_table_arn]
    }]
  }

  trust = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id } }
    }]
  })
}

data "aws_caller_identity" "current" {}

resource "aws_iam_role" "task" {
  for_each = local.services

  name               = "${var.name}-${each.key}-task"
  assume_role_policy = local.trust
}

resource "aws_iam_role_policy" "task" {
  for_each = local.services

  name   = "app"
  role   = aws_iam_role.task[each.key].id
  policy = jsonencode({ Version = "2012-10-17", Statement = local.task_statements[each.key] })
}

# What ECS itself may do to start each container. The app never gets these permissions.
resource "aws_iam_role" "execution" {
  for_each = local.services

  name               = "${var.name}-${each.key}-start"
  assume_role_policy = local.trust
}

resource "aws_iam_role_policy" "execution" {
  for_each = local.services

  name = "start"
  role = aws_iam_role.execution[each.key].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [
        {
          Sid      = "SignInToRegistry" # AWS does not allow a narrower resource here.
          Effect   = "Allow"
          Action   = ["ecr:GetAuthorizationToken"]
          Resource = ["*"]
        },
        {
          Sid      = "PullImage"
          Effect   = "Allow"
          Action   = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
          Resource = [var.repository_arn]
        },
        {
          Sid      = "WriteLogs"
          Effect   = "Allow"
          Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
          Resource = ["${var.log_group_arns[each.key]}:*"]
        },
      ],
      each.key == "worker" ? [
        {
          Sid      = "ReadSecret"
          Effect   = "Allow"
          Action   = ["secretsmanager:GetSecretValue"]
          Resource = [var.worker_secret_arn]
        },
      ] : [],
    )
  })
}
