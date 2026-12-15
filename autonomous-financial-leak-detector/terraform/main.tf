resource "random_id" "suffix" {
  byte_length = 4
}

locals {
  name_prefix = "${var.project_name}-${random_id.suffix.hex}"
}

# ---------------------------------------------------------------------------
# S3 — data bucket (single bucket: inputs + outputs)
# ---------------------------------------------------------------------------
resource "aws_s3_bucket" "demo" {
  bucket        = "${local.name_prefix}-data"
  force_destroy = true

  tags = {
    Project     = var.project_name
    Environment = "demo"
  }
}

resource "aws_s3_bucket_public_access_block" "demo" {
  bucket                  = aws_s3_bucket.demo.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# ---------------------------------------------------------------------------
# Lambda package — single-file handler (boto3 is provided by the runtime)
# ---------------------------------------------------------------------------
data "archive_file" "lambda_zip" {
  type        = "zip"
  source_file = "${path.module}/../src/lambdas/leak_detector_handler.py"
  output_path = "${path.module}/build/leak_detector.zip"
}

# ---------------------------------------------------------------------------
# IAM — Lambda execution role (least privilege)
# ---------------------------------------------------------------------------
resource "aws_iam_role" "lambda_exec" {
  name = "${local.name_prefix}-lambda-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })

  tags = { Project = var.project_name }
}

resource "aws_iam_role_policy" "lambda_policy" {
  name = "${local.name_prefix}-policy"
  role = aws_iam_role.lambda_exec.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      # CloudWatch Logs
      {
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents"
        ]
        Resource = "arn:aws:logs:${var.aws_region}:*:log-group:/aws/lambda/${local.name_prefix}-*:*"
      },
      # S3 — scoped to this project's bucket only
      {
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:PutObject",
          "s3:ListBucket"
        ]
        Resource = [
          aws_s3_bucket.demo.arn,
          "${aws_s3_bucket.demo.arn}/*"
        ]
      },
      # Bedrock — foundation models + cross-region inference profiles
      {
        Effect = "Allow"
        Action = [
          "bedrock:InvokeModel",
          "bedrock:InvokeModelWithResponseStream"
        ]
        Resource = [
          "arn:aws:bedrock:*::foundation-model/anthropic.claude*",
          "arn:aws:bedrock:*:*:inference-profile/us.anthropic.claude*"
        ]
      }
    ]
  })
}

# ---------------------------------------------------------------------------
# CloudWatch Log Group (short retention — demo only)
# ---------------------------------------------------------------------------
resource "aws_cloudwatch_log_group" "lambda_logs" {
  name              = "/aws/lambda/${local.name_prefix}-handler"
  retention_in_days = 1

  tags = { Project = var.project_name }
}

# ---------------------------------------------------------------------------
# Lambda function
# ---------------------------------------------------------------------------
resource "aws_lambda_function" "leak_detector" {
  function_name    = "${local.name_prefix}-handler"
  role             = aws_iam_role.lambda_exec.arn
  handler          = "leak_detector_handler.handler"
  runtime          = "python3.12"
  timeout          = var.lambda_timeout_seconds
  memory_size      = var.lambda_memory_mb
  filename         = data.archive_file.lambda_zip.output_path
  source_code_hash = data.archive_file.lambda_zip.output_base64sha256

  environment {
    variables = {
      AUDIT_REPORT_BUCKET = aws_s3_bucket.demo.id
      MODEL_ID            = var.bedrock_model_id
      AWS_REGION_NAME     = var.aws_region
      CONTRACTS_KEY       = "data/contracts_reference.json"
      TRANSACTIONS_KEY    = "data/demo_transactions.json"
    }
  }

  depends_on = [aws_cloudwatch_log_group.lambda_logs]

  tags = { Project = var.project_name }
}
