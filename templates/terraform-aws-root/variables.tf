variable "account_id" {
  description = "The only AWS account this configuration may change."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "An AWS account ID has 12 digits."
  }
}

variable "region" {
  description = "AWS region of the resources."
  type        = string
}

variable "environment" {
  description = "Environment name, such as staging. Used in names and tags."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,15}$", var.environment))
    error_message = "Use 2 to 16 lowercase letters, digits or dashes, starting with a letter."
  }
}

variable "owner" {
  description = "Team that answers for these resources."
  type        = string
}
