#!/usr/bin/env bash
set -e
BACKUP_DIR=/backup
mkdir -p $BACKUP_DIR/mysql $BACKUP_DIR/qdrant
DATE=$(date +%F_%H%M)

docker exec weknora-mysql mysqldump -uroot -p"$MYSQL_PASSWORD" \
  --single-transaction --routines --triggers weknora_db \
  | gzip > $BACKUP_DIR/mysql/weknora_$DATE.sql.gz

curl -sS -X POST http://127.0.0.1:6333/collections/weknora_chunks/snapshots \
  -o $BACKUP_DIR/qdrant/snapshot_$DATE.json

find $BACKUP_DIR/mysql -name '*.sql.gz' -mtime +7 -delete
find $BACKUP_DIR/qdrant -name '*.json' -mtime +7 -delete
echo "backup done: $DATE"