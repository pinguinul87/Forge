variable "name" {
  description = "Prefix for the names of all resources."
  type        = string
}

variable "cidr" {
  description = "Address range of the VPC, from /16 to /20."
  type        = string

  validation {
    condition     = can(cidrhost(var.cidr, 0)) && try(tonumber(split("/", var.cidr)[1]) >= 16 && tonumber(split("/", var.cidr)[1]) <= 20, false)
    error_message = "Give a valid IPv4 range between /16 and /20."
  }
}

variable "zones" {
  description = "Availability zones. Append new ones: the position decides the address range."
  type        = list(string)

  validation {
    condition     = length(var.zones) >= 2 && length(var.zones) <= 8 && length(distinct(var.zones)) == length(var.zones)
    error_message = "Give 2 to 8 different zones."
  }
}

variable "nat_per_zone" {
  description = "One NAT gateway per zone instead of one for all."
  type        = bool
}

variable "flow_log_retention_days" {
  description = "Days to keep the VPC flow logs."
  type        = number
}
