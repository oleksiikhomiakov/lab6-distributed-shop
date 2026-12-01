# Lab 6 - Distributed Shop (AWS, 2PC)

Система інтернет-магазину з трьох сервісів на EC2 (Shop :8080, Warehouse :8081, Bank :8082), спільної RDS MySQL (`shop`, `warehouse`, `bank`) та S3 для чеків і резервних копій. Реалізовано Рівень 1 та Рівень 2 (двофазне підтвердження).

## Розгортання в новій сесії Learner Lab

1. Оновити облікові дані AWS у `~/.aws/credentials` (AWS Details -> AWS CLI).
2. Завантажити ключ `labsuser.pem` (AWS Details -> Download PEM).
3. Створити `terraform/terraform.tfvars` на основі `terraform/terraform.tfvars.example`, вказати свою IP-адресу (`curl -s https://checkip.amazonaws.com`) та пароль БД.
4. Запустити створення інфраструктури:
   ```bash
   cd terraform
   terraform init
   terraform apply -auto-approve
   ```
5. Через 1-2 хв (поки на EC2 завершиться `user_data`) перевірити роботу:
   ```bash
   curl http://<shop_public_ip>:8080/state
   ```

## Видалення ресурсів

```bash
cd terraform
terraform destroy -auto-approve
```