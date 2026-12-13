terraform {
  required_version = ">= 1.9.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.20"
    }
  }
}

# ---------------------------------------------------------------------------
# delete_user_files Lambda function — story 16.F7.1
#
# Account-deletion step that removes every version of a user's files from both
# photo buckets and the identity-document bucket (folders <h>/ and
# Incoming/<h>/). Present in both the soft and the purge-immediately branch of
# the state machine, next to the other cleanup tasks.
#
# Placement: OUTSIDE the VPC. It talks only to S3 and needs no database, so it
# avoids the ENI cold start and the private-subnet trap (hotfix #106), like the
# other DynamoDB-only deletion steps. Because it is not VPC-attached it does not
# use the S3 gateway endpoint, so the endpoint policy plays no part in it.
#
# Timeout 300 s, 128 MB: listing and deleting a user's few dozen versions takes
# seconds. No layers; boto3 comes with the runtime and s3_versions is copied
# into the zip from src/shared.
# ---------------------------------------------------------------------------

module "lambda" {
  source = "../lambda"

  function_name = var.function_name
  handler       = "handler.handler"
  filename      = var.filename
  role_arn      = var.role_arn
  architectures = ["arm64"]
  timeout       = 300
  memory_size   = 128

  environment_variables = {
    MALE_BUCKET_NAME     = var.male_bucket_name
    FEMALE_BUCKET_NAME   = var.female_bucket_name
    DOCUMENT_BUCKET_NAME = var.document_bucket_name
  }
}
