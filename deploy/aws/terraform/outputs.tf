output "sqs_queue_url" {
  value = aws_sqs_queue.jobs.url
}

output "sqs_dlq_url" {
  value = aws_sqs_queue.dlq.url
}

output "cloudwatch_log_group" {
  value = aws_cloudwatch_log_group.infergate.name
}

output "ec2_public_ip" {
  value = var.enable_ec2_demo ? aws_instance.demo[0].public_ip : "disabled"
}
