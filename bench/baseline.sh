#!/usr/bin/env bash
# Test GPT Researcher and BeHive on the same questions and model. Works the same on Linux
# servers and in WSL. Run it again to continue where it stopped.
set -euo pipefail
cd "$(dirname "$0")/.."

usage() {
  cat <<'TEXT'
bash bench/baseline.sh setup      save your provider, key and model, then start the services
bash bench/baseline.sh check      test the key, the model and the search service
bash bench/baseline.sh run [N]    run both tools on N of our own questions (default 1)
bash bench/baseline.sh stop       stop the services; results are kept
TEXT
}

# Keys stay outside the project, so coding agents working here have no reason to read them.
settings=${CLAIMBOUND_BENCH_ENV:-$HOME/.config/claimbound/bench.env}
stack() { docker compose --env-file "$settings" -f bench/stack/compose.yml "$@"; }

need() {
  for name in "$@"; do
    command -v "$name" >/dev/null || { echo "$name is missing; see bench/README.md" >&2; exit 1; }
  done
}

load() {
  [[ -f $settings ]] || { echo "run this first: bash bench/baseline.sh setup" >&2; exit 1; }
  set -a
  # shellcheck source=/dev/null
  . "$settings"
  set +a
}

setup() {
  local url key model
  docker info >/dev/null 2>&1 || { echo "Docker isn't running or you can't use it yet" >&2; exit 1; }
  if [[ -f $settings ]]; then
    echo "using the settings already in $settings"
  else
    read -rp "Provider address [https://integrate.api.nvidia.com/v1]: " url
    read -rsp "API key (stays hidden): " key
    echo
    read -rp "Model ID: " model
    [[ -n $key && -n $model ]] || { echo "the key and the model are both needed" >&2; exit 1; }
    [[ $url$key$model =~ ^[A-Za-z0-9._:/@+=-]+$ ]] || { echo "unexpected character" >&2; exit 1; }
    (
      umask 077
      mkdir -p "$(dirname "$settings")"
      cat >"$settings" <<TEXT
OPENAI_BASE_URL=${url:-https://integrate.api.nvidia.com/v1}
OPENAI_API_KEY=$key
MODEL=$model
MAX_SECONDS=3600
STACK_SECRET=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
TEXT
    )
  fi
  stack up --detach --build --wait
  check
}

check() {
  load
  uv run --quiet python - <<'PY'
import os
import sys

import httpx

base, model = os.environ["OPENAI_BASE_URL"].rstrip("/"), os.environ["MODEL"]
# trust_env=False: the key goes only to the chosen provider, and the
# local search check below must not be sent through an env proxy.
with httpx.Client(trust_env=False) as client:
    reply = client.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
        json={"model": model, "messages": [{"role": "user", "content": "Reply with OK."}]},
        timeout=180,
    )
if reply.status_code != 200:
    sys.exit(f"model: {model} answered with error {reply.status_code}: {reply.text[:300]}")
print(f"model: {model} works")

with httpx.Client(trust_env=False) as client:
    search = client.get(
        "http://127.0.0.1:8890/search",
        params={"q": "python release schedule", "format": "json"},
        timeout=60,
    )
search.raise_for_status()
found = search.json()
if not found["results"]:
    sys.exit(f"search: no results; engines not answering: {found['unresponsive_engines']}")
print(f"search: {len(found['results'])} results")
PY
}

run() {
  check
  local limit=${1:-1} name=${MODEL//[^A-Za-z0-9.-]/_}
  local common=(--tasks bench/tasks/questions.jsonl --model "$MODEL"
    --max-seconds "$MAX_SECONDS" --limit "$limit" --retry-failed)
  RETRIEVER=searx SEARX_URL=http://127.0.0.1:8890 \
    uv run claimbound-bench run "${common[@]}" --tool gpt-researcher-0.17.0 \
    --results "bench/results/gpt-researcher-$name" \
    -- uv run --script bench/adapters/run_gpt_researcher.py
  BEHIVE_MODEL="openai/$MODEL" BEHIVE_API_KEY=$STACK_SECRET \
    BEHIVE_STOP_COMMAND="docker compose --env-file $settings -f bench/stack/compose.yml restart behive" \
    uv run claimbound-bench run "${common[@]}" --tool behive-0.9.0 \
    --results "bench/results/behive-$name" \
    -- uv run --script bench/adapters/run_behive.py
  echo "the reports are in bench/results"
}

need docker uv
case ${1:-} in
  setup | check) "$1" ;;
  run) run "${2:-1}" ;;
  stop) stack down ;;
  *) usage ;;
esac
