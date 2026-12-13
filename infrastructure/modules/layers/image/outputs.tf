output "layer_arn" {
  description = "ARN of the published image layer version — pass this to the lambda module's layers input"
  value       = aws_lambda_layer_version.image.arn
}

output "layer_version" {
  description = "Published version number of the image layer"
  value       = aws_lambda_layer_version.image.version
}
