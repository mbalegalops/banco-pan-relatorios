#!/bin/bash
# Executado pelo entrypoint do mongo só na PRIMEIRA subida (volume vazio).
# Cria o usuário do app com readWrite apenas no banco "relatorios" — o app
# nunca usa o usuário root.
set -euo pipefail

mongosh --quiet \
  --username "$MONGO_INITDB_ROOT_USERNAME" \
  --password "$MONGO_INITDB_ROOT_PASSWORD" \
  --authenticationDatabase admin <<EOF
const banco = db.getSiblingDB("relatorios");
banco.createUser({
  user: "${MONGO_APP_USER}",
  pwd: "${MONGO_APP_PASSWORD}",
  roles: [{ role: "readWrite", db: "relatorios" }],
});
EOF
