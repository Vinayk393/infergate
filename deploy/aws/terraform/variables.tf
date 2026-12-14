variable "aws_region" {
  type    = string
  default = "us-east-1"
}

variable "enable_ec2_demo" {
  type        = bool
  default     = false
  description = "Set true only for short-lived EC2 t3.micro demos (note: public IPv4 incurs ~$3.65/mo)"
}

variable "alert_email" {
  type        = string
  description = "Email address for the $1 AWS Zero/Low-Spend Budget alert"
}

variable "infergate_api_key" {
  type        = string
  sensitive   = true
  description = "Required X-API-Key enforced by gateway-cpp"
}

variable "allowed_cidr" {
  type        = string
  default     = "0.0.0.0/0"
  description = "Restrict to your IP/32 for demos"
}
