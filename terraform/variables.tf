variable "aws_region" {
  type    = string
  default = "us-east-1"
}

variable "repo_url" {
  type = string
}

variable "my_ip" {
  type = string
}

variable "key_name" {
  type    = string
  default = "vockey"
}

variable "db_username" {
  type    = string
  default = "admin"
}

variable "db_password" {
  type      = string
  sensitive = true
}