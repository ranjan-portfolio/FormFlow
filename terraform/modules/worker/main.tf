locals {
  settings = merge(var.worker_settings, {
    AWS_REGION        = var.region
    DYNAMODB_ENDPOINT = "" # Empty means the real DynamoDB, through the task role.
    DYNAMODB_TABLE    = var.decisions_table_name
    INTERNAL_API_URL  = var.mock_api_url
  })

  # The app reads the Outlook certificate from a file, so write it to one that only the app can open.
  # Exit code 2 means a setting is wrong. Waiting instead of restarting means a wrong password is
  # tried only once and cannot lock the mailbox. The log then says what to fix.
  start = <<-EOT
    if [ -n "$GRAPH_CERTIFICATE" ]; then
      umask 077
      printf '%s\n' "$GRAPH_CERTIFICATE" > /tmp/graph.pem
      export GRAPH_CERTIFICATE_FILE=/tmp/graph.pem
      unset GRAPH_CERTIFICATE
    fi
    formflow run --watch ${var.poll_seconds}
    [ $? -eq 2 ] && exec sleep infinity
    exit 1
  EOT
}

resource "aws_ecs_task_definition" "this" {
  family                   = "${var.name}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  task_role_arn            = var.task_role_arns["worker"]
  execution_role_arn       = var.execution_role_arns["worker"]

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64" # Costs less than X86_64. deploy.sh builds the image to match.
  }

  container_definitions = jsonencode([{
    name      = "worker"
    image     = var.image
    essential = true
    command   = ["sh", "-c", local.start]

    # Without an init process the stop signal is ignored and every deployment waits 30 seconds.
    linuxParameters = { initProcessEnabled = true }
    environment     = [for key in sort(keys(local.settings)) : { name = key, value = local.settings[key] }]
    secrets         = [for key in var.secret_keys : { name = key, valueFrom = "${var.worker_secret_arn}:${key}::" }]

    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = var.log_group_names["worker"]
        awslogs-region        = var.region
        awslogs-stream-prefix = "app"
      }
    }
  }])
}

resource "aws_ecs_service" "this" {
  name            = "worker"
  cluster         = var.cluster_arn
  task_definition = aws_ecs_task_definition.this.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  # Stop the old worker before the new one starts, so that two never read the mailbox together.
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100
  availability_zone_rebalancing      = "DISABLED"

  # Terraform waits until the service runs. If it cannot start, ECS goes back to the last version.
  wait_for_steady_state = true

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = var.private_subnet_ids
    security_groups  = [var.security_group_ids["worker"]]
    assign_public_ip = false
  }

  service_connect_configuration {
    enabled   = true
    namespace = var.namespace_arn
  }

  timeouts {
    create = "15m"
    update = "15m"
  }
}
