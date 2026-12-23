resource "aws_ecs_task_definition" "this" {
  family                   = "${var.name}-mock-api"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  task_role_arn            = var.task_role_arns["mock-api"]
  execution_role_arn       = var.execution_role_arns["mock-api"]

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64" # Costs less than X86_64. deploy.sh builds the image to match.
  }

  container_definitions = jsonencode([{
    name      = "mock-api"
    image     = var.image
    essential = true
    command   = ["uvicorn", "--factory", "formflow.mock_api:app", "--host", "0.0.0.0", "--port", "8200"]

    readonlyRootFilesystem = true
    portMappings           = [{ name = "http", containerPort = 8200, protocol = "tcp" }]
    environment = [
      { name = "AWS_REGION", value = var.region },
      { name = "DYNAMODB_ENDPOINT", value = "" }, # Empty means the real DynamoDB, through the task role.
    ]

    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = var.log_group_names["mock-api"]
        awslogs-region        = var.region
        awslogs-stream-prefix = "app"
      }
    }
  }])
}

resource "aws_ecs_service" "this" {
  name            = "mock-api"
  cluster         = var.cluster_arn
  task_definition = aws_ecs_task_definition.this.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  # Terraform waits until the service runs. If it cannot start, ECS goes back to the last version.
  wait_for_steady_state = true

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = var.private_subnet_ids
    security_groups  = [var.security_group_ids["mock-api"]]
    assign_public_ip = false
  }

  service_connect_configuration {
    enabled   = true
    namespace = var.namespace_arn

    service {
      port_name      = "http"
      discovery_name = "mock-api"

      client_alias {
        dns_name = "mock-api"
        port     = 8200
      }
    }
  }

  timeouts {
    create = "15m"
    update = "15m"
  }
}
