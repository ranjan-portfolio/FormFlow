output "certificate_arn" {
  description = "Issued certificate."
  value       = aws_acm_certificate_validation.this.certificate_arn
}
