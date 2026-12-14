#!/usr/bin/env bash
# The daily Reddit material inside a Claude Code cloud sandbox, for the daily briefing routine. No AI: builds the
# sharp-search image, runs brief.py in it through the sandbox's HTTPS proxy, and joins a compact digest.md.
#
#   scripts/cloud_reddit.sh OUTDIR SINCE      # SINCE: epoch seconds, an ISO time, or 24h / 2d
#
# Writes OUTDIR/index.md, OUTDIR/<sub>.md, OUTDIR/threads/<sub>/*.md and OUTDIR/digest.md (about 150 KB with the
# defaults). Subreddits: briefing_subs.txt. Settings by environment: THREADS (threads read per subreddit, default 2),
# THREAD_CHARS (per thread in the digest, default 3000), MIN (a new post counts with this many points or comments,
# default 10), NEW (new posts listed per subreddit, default 12), OLDER (older threads listed, default 5).
#
# What the sandbox needs, found by testing on 2026-12-14:
# - Docker Hub answers 429 after a few pulls from the sandbox's shared address, so base images come from mirror.gcr.io.
# - The sandbox re-signs direct TLS with its own CA: `deno install` in the build needs it (DENO_CERT), and curl_cffi in
#   the container needs the host's CA bundle through SSL_CERT_FILE.
# - Reddit answers direct requests with 403; through $HTTPS_PROXY it works (fetch.pin skips CONNECT_TO there).
#   NO_PROXY keeps the container's own calls to SearXNG local.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
OUT="$(realpath -m "$1")"
SINCE="$2"
IMAGE=sharp-search:cloud
BUNDLE="${SSL_CERT_FILE:-/root/.ccr/ca-bundle.crt}"
: "${HTTPS_PROXY:?HTTPS_PROXY is not set: this script is for the cloud sandbox}"
mkdir -p "$OUT" /tmp/reddit-state
echo "$(date -u +%FT%TZ) start"

pgrep -x dockerd > /dev/null || (dockerd > /tmp/dockerd.log 2>&1 &)
for _ in $(seq 60); do docker info > /dev/null 2>&1 && break; sleep 1; done
docker info > /dev/null

if ! docker image inspect "$IMAGE" > /dev/null 2>&1; then
  for image in $(sed -nE 's/^FROM +(--platform=[^ ]+ +)?([^ ]+).*/\2/p' "$ROOT/Dockerfile"); do
    if docker pull -q "mirror.gcr.io/$image" > /dev/null; then
      docker tag "mirror.gcr.io/$image" "$image"
    else
      echo "mirror.gcr.io has no $image; the build pulls it from Docker Hub" >&2
    fi
  done
  build="$(mktemp -d)"
  cp -a "$ROOT/." "$build/"
  # The sandbox's CA is the last certificate of the chain it presents on a direct connection.
  openssl s_client -connect registry.npmjs.org:443 -servername registry.npmjs.org -showcerts < /dev/null 2> /dev/null \
    | python3 -c "import re, sys; c = re.findall(r'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----', sys.stdin.read(), re.S); sys.stdout.write(c[-1] + chr(10))" \
    > "$build/sandbox-ca.crt"
  sed -i '/^WORKDIR \/build$/a COPY sandbox-ca.crt /sandbox-ca.crt\nENV DENO_CERT=/sandbox-ca.crt' "$build/Dockerfile"
  DOCKER_BUILDKIT=1 docker build -q --network host -t "$IMAGE" "$build" > /dev/null
  rm -rf "$build"
  echo "$(date -u +%FT%TZ) built $IMAGE"
fi

subs="$(grep -v '^\s*#' "$HERE/briefing_subs.txt" | tr -s ' \n' ',' | sed 's/^,//; s/,$//')"
[[ "$SINCE" =~ ^[0-9]+$ ]] && SINCE="$(date -u -d "@$SINCE" +%FT%TZ)"
# --track equal to --since: a fresh sandbox has no saved counts, so reading /new/ further back gains nothing.
docker run --rm --network host --user "$(id -u):$(id -g)" \
  -e HTTPS_PROXY="$HTTPS_PROXY" -e NO_PROXY=localhost,127.0.0.1 \
  -v "$BUNDLE:/ca-bundle.crt:ro" -e SSL_CERT_FILE=/ca-bundle.crt \
  -v "$OUT:/out" -v /tmp/reddit-state:/state -v "$HERE/brief.py:/app/brief.py:ro" -w /app \
  --entrypoint /usr/local/searxng/.venv/bin/python "$IMAGE" \
  -u brief.py --subs "$subs" --since "$SINCE" --track "$SINCE" --threads "${THREADS:-2}"
python3 "$HERE/digest.py" "$OUT" --subs-file "$HERE/briefing_subs.txt" --thread-chars "${THREAD_CHARS:-3000}" \
  --min "${MIN:-10}" --new "${NEW:-12}" --older "${OLDER:-5}"
echo "$(date -u +%FT%TZ) done"
