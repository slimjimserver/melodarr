#!/usr/bin/env bash
set -euo pipefail
script=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/build-image.sh
scratch=$(mktemp -d)
mkdir -p "$scratch/bin"
cat > "$scratch/bin/docker" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$MOCK_CALLS"
case "$*" in
    *BASE_IMAGE_REGISTRY=docker.io/library*) source=hub ;;
    *BASE_IMAGE_REGISTRY=public.ecr.aws/docker/library*) source=ecr ;;
    *) exit 99 ;;
esac
if [[ "$source" == hub ]]; then
    case "$MOCK_CASE" in
        quota|both-fail|restore-miss)
            echo 'ERROR: failed to build: failed to solve: docker.io/library/node:24-alpine: failed to resolve source metadata: 429 Too Many Requests'
            exit 21 ;;
        registry-503)
            echo 'ERROR: failed to solve: docker.io/library/python:3.13-slim: failed to resolve source metadata: 503 Service Unavailable'
            exit 25 ;;
        code-error)
            echo 'ERROR: failed to solve: process "pnpm run build" did not complete successfully: exit code: 1'
            exit 22 ;;
        unrelated-429)
            echo 'ERROR: failed to solve: process "pip install" failed: HTTP 429 Too Many Requests'
            exit 23 ;;
    esac
elif [[ "$MOCK_CASE" == both-fail ]]; then
    echo 'ERROR: failed to solve: public.ecr.aws/docker/library/python:3.13-slim: failed to resolve source metadata: 429 Too Many Requests'
    exit 24
fi
for arg in "$@"; do
    if [[ "$arg" == type=local,dest=* ]]; then
        dest=${arg#type=local,dest=}
        dest=${dest%,mode=max,ignore-error=true}
        printf '{}\n' > "$dest/index.json"
    fi
done
MOCK
chmod +x "$scratch/bin/docker"
export PATH="$scratch/bin:$PATH"
export MOCK_CALLS="$scratch/calls"

run_case() {
    export MOCK_CASE=$1
    local expected_status=$2 expected_calls=$3 hit=${4:-false}
    export BUILDX_CACHE_DIR="$scratch/$MOCK_CASE-cache" BUILDX_CACHE_HIT="$hit"
    : > "$MOCK_CALLS"
    if [[ "$hit" == true || "$MOCK_CASE" == restore-miss ]]; then
        mkdir -p "$BUILDX_CACHE_DIR"
        printf '{}\n' > "$BUILDX_CACHE_DIR/index.json"
    fi
    local status=0
    bash "$script" melodarr-test v0.6.7 || status=$?
    [[ "$status" == "$expected_status" ]]
    [[ "$(wc -l < "$MOCK_CALLS")" -eq "$expected_calls" ]]
    grep -q -- 'MELODARR_VERSION=v0.6.7' "$MOCK_CALLS"
    grep -q -- '--load' "$MOCK_CALLS"
    if [[ "$expected_calls" == 2 ]]; then
        grep -q 'BASE_IMAGE_REGISTRY=public.ecr.aws/docker/library' "$MOCK_CALLS"
    fi
    if [[ "$expected_status" == 0 ]]; then
        [[ -f "$BUILDX_CACHE_DIR/index.json" ]]
    fi
    if [[ "$hit" == true ]]; then
        grep -q -- '--cache-from' "$MOCK_CALLS"
        if grep -q -- '--cache-to' "$MOCK_CALLS"; then return 1; fi
    fi
    if [[ "$MOCK_CASE" == restore-miss ]]; then
        grep -q -- '--cache-from' "$MOCK_CALLS"
        grep -q -- '--cache-to' "$MOCK_CALLS"
    fi
    printf 'PASS: %s\n' "$MOCK_CASE"
}

run_case normal 0 1
run_case quota 0 2
run_case code-error 22 1
run_case unrelated-429 23 1
run_case both-fail 24 2
run_case cache-hit 0 1 true
run_case registry-503 0 2
run_case restore-miss 0 2
