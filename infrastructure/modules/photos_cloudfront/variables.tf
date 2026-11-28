variable "environment" {
  description = "Deployment environment name (e.g. dev, prod)."
  type        = string
}

variable "male_bucket_name" {
  description = "Name (id) of the male S3 photo bucket. Used to build the S3 regional domain and for resource tags."
  type        = string
}

variable "male_bucket_arn" {
  description = "ARN of the male S3 photo bucket. Used in the bucket policy that grants the OAC read access."
  type        = string
}

variable "male_bucket_domain" {
  description = "Regional S3 domain name for the male bucket (e.g. knotify-photos-male-dev-xx.s3.eu-central-1.amazonaws.com). Used as the CloudFront origin domain_name."
  type        = string
}

variable "female_bucket_name" {
  description = "Name (id) of the female S3 photo bucket."
  type        = string
}

variable "female_bucket_arn" {
  description = "ARN of the female S3 photo bucket. Used in the bucket policy that grants the OAC read access."
  type        = string
}

variable "female_bucket_domain" {
  description = "Regional S3 domain name for the female bucket (e.g. knotify-photos-female-dev-xx.s3.eu-central-1.amazonaws.com). Used as the CloudFront origin domain_name."
  type        = string
}

variable "price_class" {
  description = "CloudFront price class. PriceClass_100 restricts edge locations to NA + EU."
  type        = string
  default     = "PriceClass_100"
}

variable "tags" {
  description = "Additional resource tags merged onto all resources in this module."
  type        = map(string)
  default     = {}
}
