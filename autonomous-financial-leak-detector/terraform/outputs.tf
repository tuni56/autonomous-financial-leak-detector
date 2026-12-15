output "s3_bucket_name" {
  description = "Bucket with input data, contracts and output reports"
  value       = aws_s3_bucket.demo.id
}

output "lambda_function_name" {
  description = "Lambda function name"
  value       = aws_lambda_function.leak_detector.function_name
}

output "run_demo_command" {
  description = "Upload data, invoke the Lambda and print the executive summary"
  value       = "./run_demo.sh --bucket ${aws_s3_bucket.demo.id} --function ${aws_lambda_function.leak_detector.function_name} --region ${var.aws_region}"
}

output "verify_commands" {
  description = "List and read the reports written to S3, and tail the Lambda logs"
  value       = <<-EOT
    aws s3 ls s3://${aws_s3_bucket.demo.id}/reports/ --region ${var.aws_region}
    aws s3 cp s3://${aws_s3_bucket.demo.id}/reports/$(aws s3 ls s3://${aws_s3_bucket.demo.id}/reports/ --region ${var.aws_region} | sort | tail -1 | awk '{print $4}') - --region ${var.aws_region} | python3 -m json.tool
    aws logs tail /aws/lambda/${aws_lambda_function.leak_detector.function_name} --since 10m --region ${var.aws_region}
  EOT
}

output "destroy_command" {
  description = "Remove every resource created by this demo"
  value       = "terraform -chdir=terraform destroy -auto-approve"
}
