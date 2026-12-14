# =============================================================================
# InferGate Cost-Safe AWS Demo Terraform (NO EKS, NO RDS, NO Grafana on EC2)
# WARNING: Check AWS Billing eligibility (Free Tier / credits) before applying.
# Public IPv4 addresses on EC2 incur ~$3.65/mo (~$0.005/hr). Destroy immediately
# after demoing using ./destroy.sh.
# =============================================================================

terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

resource "aws_sqs_queue" "dlq" {
  name                      = "infergate-jobs-dlq"
  message_retention_seconds = 604800
}

resource "aws_sqs_queue" "jobs" {
  name                       = "infergate-jobs"
  visibility_timeout_seconds = 30
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq.arn
    maxReceiveCount     = 5
  })
}

resource "aws_cloudwatch_log_group" "infergate" {
  name              = "/infergate/demo"
  retention_in_days = 7
}

resource "aws_budgets_budget" "low_spend" {
  name         = "infergate-zero-spend-alert"
  budget_type  = "COST"
  limit_amount = "1"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }
}

data "aws_ami" "al2023" {
  most_recent = true
  owners      = ["amazon"]
  filter {
    name   = "name"
    values = ["al2023-ami-2023*-x86_64"]
  }
}

resource "aws_security_group" "demo" {
  count       = var.enable_ec2_demo ? 1 : 0
  name        = "infergate-demo-sg"
  description = "Allow only InferGate gateway port 8080 (X-API-Key enforced)"

  ingress {
    from_port   = 8080
    to_port     = 8080
    protocol    = "tcp"
    cidr_blocks = [var.allowed_cidr]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_instance" "demo" {
  count                       = var.enable_ec2_demo ? 1 : 0
  ami                         = data.aws_ami.al2023.id
  instance_type               = "t3.micro"
  vpc_security_group_ids      = [aws_security_group.demo[0].id]
  associate_public_ip_address = true

  user_data = <<-EOF
    #!/bin/bash
    dnf install -y docker git
    systemctl enable --now docker
  EOF

  tags = {
    Name = "infergate-aws-lite-demo"
  }
}
