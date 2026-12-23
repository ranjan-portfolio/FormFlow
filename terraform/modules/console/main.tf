resource "aws_ecs_task_definition" "this" {
  family                   = "${var.name}-console"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  task_role_arn            = var.task_role_arns["console"]
  execution_role_arn       = var.execution_role_arns["console"]

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64" # Costs less than X86_64. deploy.sh builds the image to match.
  }

  container_definitions = jsonencode([{
    name      = "console"
    image     = var.image
    essential = true
    command   = ["uvicorn", "--factory", "formflow.console:app", "--host", "0.0.0.0", "--port", "8100"]

    readonlyRootFilesystem = true
    portMappings           = [{ name = "http", containerPort = 8100, protocol = "tcp" }]
    environment = [
      { name = "AWS_REGION", value = var.region },
      { name = "DYNAMODB_ENDPOINT", value = "" }, # Empty means the real DynamoDB, through the task role.
      { name = "DYNAMODB_TABLE", value = var.decisions_table_name },
    ]

    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = var.log_group_names["console"]
        awslogs-region        = var.region
        awslogs-stream-prefix = "app"
      }
    }
  }])
}

resource "aws_ecs_service" "this" {
  name            = "console"
  cluster         = var.cluster_arn
  task_definition = aws_ecs_task_definition.this.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  health_check_grace_period_seconds = 60

  # Terraform waits until the service runs. If it cannot start, ECS goes back to the last version.
  wait_for_steady_state = true

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = var.private_subnet_ids
    security_groups  = [var.security_group_ids["console"]]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = var.console_target_group_arn
    container_name   = "console"
    container_port   = 8100
  }

  timeouts {
    create = "15m"
    update = "15m"
  }
}
