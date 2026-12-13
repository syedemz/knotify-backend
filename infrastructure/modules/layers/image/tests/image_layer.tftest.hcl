# Image layer module tests — story 16.F2.2 (hermetic, command = plan).

mock_provider "aws" {}

run "layer_has_python314_arm64_and_environment_scoped_name" {
  command = plan

  variables {
    environment = "dev"
    zip_path    = "tests/fixtures/dummy_image.zip"
  }

  assert {
    condition     = aws_lambda_layer_version.image.compatible_runtimes == toset(["python3.14"])
    error_message = "compatible_runtimes must be exactly python3.14"
  }

  assert {
    condition     = aws_lambda_layer_version.image.compatible_architectures == toset(["arm64"])
    error_message = "compatible_architectures must be exactly arm64"
  }

  assert {
    condition     = aws_lambda_layer_version.image.layer_name == "knotify-dev-image"
    error_message = "Layer name must be knotify-dev-image in dev"
  }
}

run "layer_arn_output_is_wired_to_layer_version" {
  command = apply

  variables {
    environment = "prod"
    zip_path    = "tests/fixtures/dummy_image.zip"
  }

  assert {
    condition     = output.layer_arn == aws_lambda_layer_version.image.arn
    error_message = "layer_arn output must come from the image layer version"
  }
}
