terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

data "aws_ami" "al2023" {
  most_recent = true
  owners      = ["amazon"]

  filter {
    name   = "name"
    values = ["al2023-ami-2023.*-x86_64"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

resource "random_id" "suffix" {
  byte_length = 4
}

resource "terraform_data" "receipts" {
  input = "lab6-shop-${random_id.suffix.hex}"

  provisioner "local-exec" {
    interpreter = ["PowerShell", "-Command"]
    command     = "aws s3api head-bucket --bucket ${self.input} 2>$null; if ($LASTEXITCODE -ne 0) { aws s3 mb s3://${self.input} --region us-east-1 }"
  }

  provisioner "local-exec" {
    when        = destroy
    interpreter = ["PowerShell", "-Command"]
    command     = "aws s3 rb s3://${self.input} --force; exit 0"
  }
}

resource "aws_security_group" "shop" {
  name        = "lab6-sg-shop"
  description = "Shop SG"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    from_port   = 8080
    to_port     = 8080
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.my_ip]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "warehouse" {
  name        = "lab6-sg-warehouse"
  description = "Warehouse SG"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    from_port       = 8081
    to_port         = 8081
    protocol        = "tcp"
    security_groups = [aws_security_group.shop.id]
  }

  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.my_ip]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "bank" {
  name        = "lab6-sg-bank"
  description = "Bank SG"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    from_port       = 8082
    to_port         = 8082
    protocol        = "tcp"
    security_groups = [aws_security_group.shop.id]
  }

  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.my_ip]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "rds" {
  name        = "lab6-sg-rds"
  description = "RDS SG"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    from_port = 3306
    to_port   = 3306
    protocol  = "tcp"
    security_groups = [
      aws_security_group.shop.id,
      aws_security_group.warehouse.id,
      aws_security_group.bank.id,
    ]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_db_subnet_group" "main" {
  name       = "lab6-rds-subnets"
  subnet_ids = data.aws_subnets.default.ids
}

resource "aws_db_instance" "main" {
  identifier             = "lab6-rds-mysql"
  engine                 = "mysql"
  engine_version         = "8.0"
  instance_class         = "db.t3.micro"
  allocated_storage      = 20
  storage_type           = "gp2"
  username               = var.db_username
  password               = var.db_password
  multi_az               = false
  publicly_accessible    = false
  skip_final_snapshot    = true
  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.rds.id]

  tags = {
    Name = "lab6-rds-mysql"
  }
}

resource "aws_instance" "warehouse" {
  ami                    = data.aws_ami.al2023.id
  instance_type          = "t3.micro"
  key_name               = var.key_name
  iam_instance_profile   = "LabInstanceProfile"
  vpc_security_group_ids = [aws_security_group.warehouse.id]

  user_data = <<-EOF
    #!/bin/bash
    set -euxo pipefail
    dnf install -y git python3-pip mariadb105
    git clone ${var.repo_url} /opt/lab6
    pip3 install -r /opt/lab6/services/requirements.txt

    cat <<ENV > /etc/warehouse-base.env
    DB_HOST=${aws_db_instance.main.address}
    DB_PORT=3306
    DB_USER=${var.db_username}
    DB_PASS=${var.db_password}
    DB_NAME=warehouse
    ENV

    echo "NAIVE_STOCK=0" > /etc/warehouse.env

    cat <<UNIT > /etc/systemd/system/warehouse.service
    [Unit]
    Description=Warehouse Service
    After=network.target

    [Service]
    Type=simple
    WorkingDirectory=/opt/lab6/services/warehouse
    EnvironmentFile=/etc/warehouse-base.env
    EnvironmentFile=-/etc/warehouse.env
    ExecStart=/usr/bin/python3 -u /opt/lab6/services/warehouse/app.py
    Restart=always
    RestartSec=2

    [Install]
    WantedBy=multi-user.target
    UNIT

    systemctl daemon-reload
    systemctl enable --now warehouse
  EOF

  tags = {
    Name = "lab6-warehouse"
  }
}

resource "aws_instance" "bank" {
  ami                    = data.aws_ami.al2023.id
  instance_type          = "t3.micro"
  key_name               = var.key_name
  iam_instance_profile   = "LabInstanceProfile"
  vpc_security_group_ids = [aws_security_group.bank.id]

  user_data = <<-EOF
    #!/bin/bash
    set -euxo pipefail
    dnf install -y git python3-pip mariadb105
    git clone ${var.repo_url} /opt/lab6
    pip3 install -r /opt/lab6/services/requirements.txt

    cat <<ENV > /etc/bank-base.env
    DB_HOST=${aws_db_instance.main.address}
    DB_PORT=3306
    DB_USER=${var.db_username}
    DB_PASS=${var.db_password}
    DB_NAME=bank
    ENV

    cat <<UNIT > /etc/systemd/system/bank.service
    [Unit]
    Description=Bank Service
    After=network.target

    [Service]
    Type=simple
    WorkingDirectory=/opt/lab6/services/bank
    EnvironmentFile=/etc/bank-base.env
    ExecStart=/usr/bin/python3 -u /opt/lab6/services/bank/app.py
    Restart=always
    RestartSec=2

    [Install]
    WantedBy=multi-user.target
    UNIT

    systemctl daemon-reload
    systemctl enable --now bank
  EOF

  tags = {
    Name = "lab6-bank"
  }
}

resource "aws_instance" "shop" {
  ami                    = data.aws_ami.al2023.id
  instance_type          = "t3.micro"
  key_name               = var.key_name
  iam_instance_profile   = "LabInstanceProfile"
  vpc_security_group_ids = [aws_security_group.shop.id]

  user_data = <<-EOF
    #!/bin/bash
    set -euxo pipefail
    dnf install -y git python3-pip mariadb105
    git clone ${var.repo_url} /opt/lab6
    pip3 install -r /opt/lab6/services/requirements.txt
    chmod +x /opt/lab6/scripts/backup.sh

    cat <<ENV > /etc/shop-base.env
    DB_HOST=${aws_db_instance.main.address}
    DB_PORT=3306
    DB_USER=${var.db_username}
    DB_PASS=${var.db_password}
    DB_NAME=shop
    WAREHOUSE_URL=http://${aws_instance.warehouse.private_ip}:8081
    BANK_URL=http://${aws_instance.bank.private_ip}:8082
    S3_BUCKET=${terraform_data.receipts.output}
    AWS_REGION=${var.aws_region}
    ENV

    cat <<ENV > /etc/shop.env
    MODE=level1
    DECISION_DELAY=0
    ENV

    cat <<UNIT > /etc/systemd/system/shop.service
    [Unit]
    Description=Shop Service
    After=network.target

    [Service]
    Type=simple
    WorkingDirectory=/opt/lab6/services/shop
    EnvironmentFile=/etc/shop-base.env
    EnvironmentFile=-/etc/shop.env
    ExecStart=/usr/bin/python3 -u /opt/lab6/services/shop/app.py
    Restart=always
    RestartSec=2

    [Install]
    WantedBy=multi-user.target
    UNIT

    systemctl daemon-reload
    systemctl enable --now shop
  EOF

  tags = {
    Name = "lab6-shop"
  }
}