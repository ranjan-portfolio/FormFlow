output "console_target_group_arn" {
  description = "The console registers its containers here."
  value       = aws_lb_target_group.console.arn
}

output "console_url" {
  description = "Address staff open."
  value       = "https://${var.domain}"
}

output "sign_in_redirect_uri" {
  description = "Add this redirect URI to the Entra ID app registration."
  value       = "https://${var.domain}/oauth2/idpresponse"
}
