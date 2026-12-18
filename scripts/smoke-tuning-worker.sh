#!/usr/bin/env bash
set -euo pipefail

if (( $# < 1 )); then
  printf 'Usage: %s NEW_OUTPUT_DIRECTORY [GRADLE_OPTIONS...]\n' "$0" >&2
  exit 2
fi

output=$1
shift
ml=$(cd -- "$(dirname -- "$0")/.." && pwd)
checkout_root=$(dirname -- "$ml")
ksmt=$checkout_root/ksmt
tuner=$checkout_root/ksmt-ml-tuner
tsa=$checkout_root/tsa
python=${KSMT_WORKER_PYTHON:-$ml/.venv/bin/python}
gradle=${KSMT_GRADLE:-$ksmt/gradlew}
contract=tsa-test/src/test/resources/demo/boc/integer-underflow.boc
space=$ml/configs/cvc5-regular-bv-parameter-space-v0.json
candidate_count=8
seed=17
method_timeout=20
solver_timeout=5
trial_timeout=15

for repo in "$ml" "$ksmt" "$tuner" "$tsa"; do
  git -C "$repo" rev-parse --verify HEAD >/dev/null
done
mkdir -- "$output"
output=$(cd -- "$output" && pwd)
export PYTHONPATH="$ml/src"

"$python" -m ksmt_ml.parameter_space tsa-live \
  --parameter-space "$space" \
  --output "$output/tsa-live-space.json"

{
  for pair in "ksmt-ml:$ml" "ksmt:$ksmt" "ksmt-ml-tuner:$tuner" "tsa:$tsa"; do
    repo_name=${pair%%:*}
    repo_path=${pair#*:}
    printf '%s=%s\n' "$repo_name" "$(git -C "$repo_path" rev-parse HEAD)"
    if ! git -C "$repo_path" diff --quiet HEAD --; then
      printf '%s-tracked-changes=true\n' "$repo_name"
    fi
  done
  printf 'seed=%s\ntrials-per-algorithm=%s\nmethod-timeout-seconds=%s\nsolver-timeout-seconds=%s\ntrial-timeout-seconds=%s\n' \
    "$seed" "$candidate_count" "$method_timeout" "$solver_timeout" "$trial_timeout"
  printf 'fixture-sha256=%s\n' "$(sha256sum < "$tsa/$contract" | cut -d' ' -f1)"
  printf 'parameter-space-sha256=%s\n' "$(sha256sum < "$output/tsa-live-space.json" | cut -d' ' -f1)"
  "$python" --version
  "$python" -m pip freeze --all
} >"$output/revisions.txt"

"$gradle" --console=plain -p "$tsa" -PuseLocalTuningContracts=true \
  "$@" :tsa-tuning:check :tsa-tuning:runTuningMvp \
  -Pcontract="$contract" -PworkDir="$output/worker" \
  -Pcandidates="$candidate_count" -Pseed="$seed" -PmethodTimeoutSeconds="$method_timeout" \
  -PsolverTimeoutSeconds="$solver_timeout" -PtrialTimeoutSeconds="$trial_timeout" \
  -PworkerPython="$python" -PworkerParameterSpace="$output/tsa-live-space.json" 2>&1 | tee "$output/smoke.log"

for algorithm in random-search-v0 evolution-search-v0 smac3-v0; do
  test -s "$output/worker/$algorithm-configuration.json"
  grep -Fx "external-worker $algorithm: fresh analysis verified" "$output/smoke.log"
done
