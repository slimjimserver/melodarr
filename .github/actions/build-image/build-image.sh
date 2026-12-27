#!/usr/bin/env bash
# Fail over only on a confirmed base registry transport/quota failure.
set -euo pipefail
image=${1:?image tag required}
version=${2:-development}
cache_dir=${BUILDX_CACHE_DIR:?cache directory required}
cache_hit=${BUILDX_CACHE_HIT:-false}
cache_from=()
if [[ -f "$cache_dir/index.json" ]]; then
    cache_from=(--cache-from "type=local,src=$cache_dir")
fi
log=$(mktemp)
staging=""

build() {
    local registry=$1
    local -a cache_to=()
    if [[ "$cache_hit" != true ]]; then
        staging=$(mktemp -d "$cache_dir.new.XXXXXX") || return
        cache_to=(--cache-to "type=local,dest=$staging,mode=max,ignore-error=true")
    fi
    docker buildx build --load --progress=plain \
        --build-arg "BASE_IMAGE_REGISTRY=$registry" \
        --build-arg "MELODARR_VERSION=$version" \
        --file Dockerfile --tag "$image" \
        "${cache_from[@]}" "${cache_to[@]}" . 2>&1 | tee "$log"
}

registry_failure() {
    # Only match the final BuildKit error for a Docker Hub registry operation,
    # not a 429 from an unrelated application dependency or build command.
    grep -Ei 'ERROR: (failed to build: )?failed to solve:.*(docker\.io|docker\.com)' "$log" |
        grep -Ei 'failed to (resolve source metadata|copy|fetch|do request|pull|authorize)' |
        grep -Ei 'too many requests|toomanyrequests|500 Internal Server Error|502 Bad Gateway|503 Service Unavailable|504 Gateway Timeout|i/o timeout|TLS handshake timeout|connection reset|temporary failure in name resolution' >/dev/null
}

if build docker.io/library; then
    :
else
    result=$?
    if ! registry_failure; then
        exit "$result"
    fi
    echo "::warning::Docker Hub base image registry unavailable; trying ECR Public once."
    build public.ecr.aws/docker/library
fi

# Replace a restored cache only after successful export. Avoid indefinite
# layer accumulation by exporting to a fresh directory.
if [[ -n "$staging" && -f "$staging/index.json" ]]; then
    if [[ -d "$cache_dir" ]]; then
        previous=$(mktemp -d "$cache_dir.previous.XXXXXX")
        mv -- "$cache_dir" "$previous/cache"
    fi
    mv -- "$staging" "$cache_dir"
fi