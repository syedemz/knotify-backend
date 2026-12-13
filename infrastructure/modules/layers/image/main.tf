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
# Image Lambda layer
#
# Packages Pillow (cp314 manylinux_2_28_aarch64 wheel) and the knotify_image
# package (photo_variants). The zip artifact is produced by running:
#
#   bash infrastructure/src/layers/image/build.sh
#
# from the repository root before `terraform apply` (make package-all does it).
# ---------------------------------------------------------------------------

resource "aws_lambda_layer_version" "image" {
  layer_name  = "knotify-${var.environment}-image"
  description = "Pillow 13.0.0, knotify_image photo_variants"

  filename         = var.zip_path
  source_code_hash = filebase64sha256(var.zip_path)

  compatible_runtimes      = ["python3.14"]
  compatible_architectures = ["arm64"]
}
