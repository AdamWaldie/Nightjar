#!/bin/sh
# The container's command (docker/Dockerfile.app): fetch the model the first time, serve it with the page, stay.
bin="${COLIBRI_HOME:-/opt/colibri}/terminal/bin/colibri"
data="${COLIBRI_DATA:-/data}"
if [ -n "${COLIBRI_ENGINE:-}" ]; then      # one person's page, beside the engine of the team (docker/team.py)
  [ -n "${COLI_UI_PROXY_KEY:-}" ] || { echo "COLI_UI_PROXY_KEY is missing" >&2; exit 1; }
  exec "$bin" ui --host 0.0.0.0 --port 8790 --backend "$COLIBRI_ENGINE" --no-browser
fi
if [ "$(printf %s "${COLI_UI_PASSWORD:-}" | wc -c)" -lt 12 ]; then
  echo "set COLI_UI_PASSWORD, at least 12 characters: the page runs commands and is reached over a network" >&2
  exit 1
fi
trap '"$bin" stop; exit 0' TERM INT
"$bin" launch "${COLIBRI_MODEL:-RedSage-Qwen3-8B}" --data-dir "$data/models" --context "${COLIBRI_CONTEXT:-auto}" \
  --parallel "${COLIBRI_PARALLEL:-2}" --access lan ${COLI_API_KEY:+--api-key-env COLI_API_KEY} --yes --no-tui &
wait $! || exit 1
missed=0      # changing the model on the page restarts the server: only a long silence ends the container
while [ "$missed" -lt 60 ]; do
  sleep 10 & wait $!
  if curl -fsS -m 5 -o /dev/null http://127.0.0.1:8790/login; then missed=0; else missed=$((missed + 1)); fi
done
echo "colibri has not answered for 10 minutes" >&2
exit 1
