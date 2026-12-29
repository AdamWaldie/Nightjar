#!/bin/sh
# The container's command (docker/Dockerfile.app): fetch the model the first time, serve it with the page, stay.
bin="${COLIBRI_HOME:-/opt/colibri}/terminal/bin/colibri"
data="${COLIBRI_DATA:-/data}"
if [ "$(printf %s "${COLI_UI_PASSWORD:-}" | wc -c)" -lt 12 ]; then
  echo "set COLI_UI_PASSWORD, at least 12 characters: the page runs commands and is reached over a network" >&2
  exit 1
fi
if [ -z "${COLI_PACK:-}" ] && [ -f "${COLIBRI_HOME:-/opt/colibri}/pack.zip" ]; then
  COLI_PACK="${COLIBRI_HOME:-/opt/colibri}/pack.zip"; export COLI_PACK
fi
trap '"$bin" stop; exit 0' TERM INT
"$bin" launch "${COLIBRI_MODEL:-RedSage-Qwen3-8B}" --data-dir "$data/models" --context "${COLIBRI_CONTEXT:-auto}" \
  --parallel "${COLIBRI_PARALLEL:-2}" --access lan --yes --no-tui &
wait $! || exit 1
missed=0      # changing the model on the page restarts the server: only a long silence ends the container
while [ "$missed" -lt 60 ]; do
  sleep 10 & wait $!
  if curl -fsS -m 5 -o /dev/null http://127.0.0.1:8790/login; then missed=0; else missed=$((missed + 1)); fi
done
echo "colibri has not answered for 10 minutes" >&2
exit 1
