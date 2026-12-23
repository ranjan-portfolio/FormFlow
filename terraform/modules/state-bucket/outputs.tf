output "state_bucket" {
  description = "Bucket that holds every other module's state file."
  value       = aws_s3_bucket.state.id
}
