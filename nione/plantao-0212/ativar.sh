#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
day=${PLANTAO_DAY:-2026-12-02}
case "$day" in
  2026-12-02) suffix=0212; count=24 ;;
  2026-12-04) suffix=0412; count=7 ;;
  *) echo "Seleção indisponível para $day" >&2; exit 1 ;;
esac
name="nione-alertas-telegram-$suffix"
image="nione-plantao:${day//-/}"
state="/workspace/estado-nione-$suffix"
if docker ps --format '{{.Names}}' | grep -E '^nione-alertas-telegram(-[0-9]+)?$' | grep -Fvx "$name"; then
  echo 'Já existe um remetente ativo.' >&2
  exit 1
fi
if docker inspect --format '{{.State.Running}}' nione-alertas-telegram 2>/dev/null | grep -qx true; then
  echo 'O remetente original já está ativo.' >&2
  exit 1
fi
test -s /workspace/.nione-privado/plantao.json
test -d "$state"
if ! docker image inspect "$image" >/dev/null 2>&1; then
  if [[ -d app ]]; then
    docker build -t "$image" .
  else
    docker build -t "$image" --build-arg PLANTAO_DAY="$day" --build-arg PLANTAO_FIXTURES="$count" -f Dockerfile.repositorio ..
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
    --mount type=bind,src="$state",dst=/state "$image"
fi
