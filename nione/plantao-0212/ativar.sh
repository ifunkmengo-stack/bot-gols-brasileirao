#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
name=nione-alertas-telegram-0212
image=nione-plantao:20261202
if docker inspect --format '{{.State.Running}}' nione-alertas-telegram 2>/dev/null | grep -qx true; then
  echo 'O remetente original já está ativo.' >&2
  exit 1
fi
test -s /workspace/.nione-privado/plantao.json
test -d /workspace/estado-nione-0212
if ! docker image inspect "$image" >/dev/null 2>&1; then
  if [[ -d app ]]; then
    docker build -t "$image" .
  else
    docker build -t "$image" -f Dockerfile.repositorio ..
  fi
fi
if docker container inspect "$name" >/dev/null 2>&1; then
  docker start "$name"
else
  docker run -d --name "$name" --restart unless-stopped --read-only --cap-drop ALL \
    --security-opt no-new-privileges --log-opt max-size=2m --log-opt max-file=2 \
    -e HTTP_PROXY -e HTTPS_PROXY -e NO_PROXY -e http_proxy -e https_proxy -e no_proxy \
    -e SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    --mount type=bind,src=/etc/hosts,dst=/etc/hosts,readonly \
    --mount type=bind,src=/etc/ssl/certs/ca-certificates.crt,dst=/etc/ssl/certs/ca-certificates.crt,readonly \
    --mount type=bind,src=/workspace/.nione-privado/plantao.json,dst=/run/nione-config.json,readonly \
    --mount type=bind,src=/workspace/estado-nione-0212,dst=/state "$image"
fi
