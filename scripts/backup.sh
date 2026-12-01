#!/usr/bin/env bash
set -euo pipefail

source /etc/shop-base.env

TS=$(date -u +"%Y%m%d_%H%M%S")
OUT="/tmp/backup_${TS}.sql"

mysqldump -h "${DB_HOST}" -u "${DB_USER}" -p"${DB_PASS}" \
  --single-transaction --databases shop warehouse bank > "${OUT}"

aws s3 cp "${OUT}" "s3://${S3_BUCKET}/backups/backup_${TS}.sql"
rm -f "${OUT}"

aws s3 ls "s3://${S3_BUCKET}/backups/"