output "shop_url" {
  value = "http://${aws_instance.shop.public_ip}:8080"
}

output "shop_public_ip" {
  value = aws_instance.shop.public_ip
}

output "warehouse_public_ip" {
  value = aws_instance.warehouse.public_ip
}

output "warehouse_private_ip" {
  value = aws_instance.warehouse.private_ip
}

output "bank_public_ip" {
  value = aws_instance.bank.public_ip
}

output "bank_private_ip" {
  value = aws_instance.bank.private_ip
}

output "rds_endpoint" {
  value = aws_db_instance.main.address
}

output "s3_bucket" {
  value = terraform_data.receipts.output
}