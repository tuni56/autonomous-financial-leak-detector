variable "aws_region" {
  description = "AWS region for all resources"
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Prefix for all resource names"
  type        = string
  default     = "afld-demo"
}

variable "bedrock_model_id" {
  description = "Bedrock model ID (cross-region inference profile or standard model ID)"
  type        = string
  default     = "us.anthropic.claude-sonnet-4-6"
}

variable "lambda_timeout_seconds" {
  description = "Lambda timeout — increase if Bedrock is slow under load"
  type        = number
  default     = 300
}

variable "lambda_memory_mb" {
  description = "Lambda memory in MB"
  type        = number
  default     = 512
}
