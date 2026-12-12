#!/usr/bin/env bash
# Two dedicated vLLM replicas on one machine. Run serve0 and serve1 in separate terminals.
set -euo pipefail
cd "$(dirname "$0")/.."
dir="${RUN_DIR:-runs/a100}"
mkdir -p "$dir"
case "${1:-help}" in
  lab)
    exec python examples/lab.py
    ;;
  serve0|serve1)
    gpu="${1#serve}"
    export CUDA_VISIBLE_DEVICES="$gpu"
    exec vllm serve "${MODEL_DIR:?set MODEL_DIR to a local model directory}" \
      --served-model-name "${MODEL_ID:?set MODEL_ID to the exact model and revision alias}" \
      --host 127.0.0.1 --port "$((${BASE_PORT:-8000} + gpu))" --tensor-parallel-size 1 \
      --max-model-len 4096 --no-enable-prefix-caching --gpu-memory-utilization 0.85
    ;;
  pilot|collect)
    common=(--ports "${BASE_PORT:-8000}" "$((${BASE_PORT:-8000} + 1))" --model "${MODEL_ID:?set MODEL_ID}" --pool "${POOL:-lab-a100}" \
      --speed "${SPEED:?set SPEED in tokens/s}" --slo "${SLO_MS:?set SLO_MS}")
    if [[ $1 == pilot ]]; then
      python -m rm_decision.collect "${common[@]}" --count 32 --concurrency 2 --out "$dir/pilot.jsonl"
      python - "$dir/pilot.jsonl" <<'PY'
import json, statistics, sys
times = [json.loads(line)["outcome"]["ttft_ms"] for line in open(sys.argv[1])]
print("First text ms (min, median, max):", min(times), statistics.median(times), max(times))
PY
      exit
    fi
    for split in train test; do
      count="${TRAIN_N:-1024}"
      seed=74
      if [[ $split == test ]]; then count="${TEST_N:-256}"; seed=174; fi
      for c in 1 4 12; do
        python -m rm_decision.collect "${common[@]}" --count "$count" --concurrency "$c" \
          --seed "$((seed+c))" --out "$dir/$split-$c.jsonl"
      done
      (set -C; cat "$dir/$split-"{1,4,12}.jsonl > "$dir/$split.jsonl")
      sleep 1
    done
    ;;
  auto)
    # Keep both serving GPUs free. On this path training uses CPU only.
    export CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=1
    init=()
    if [[ ${ENGINE:-logit} == dt && ${INITIAL:-} != "" ]]; then init=(--initial "$INITIAL"); fi
    exec python -m rm_decision.loop "${init[@]}" --state "$dir/auto" --probe \
      --ports "${BASE_PORT:-8000}" "$((${BASE_PORT:-8000} + 1))" \
      --model "${MODEL_ID:?set MODEL_ID}" --pool "${POOL:-lab-a100}" \
      --speed "${SPEED:?set SPEED in tokens/s}" --slo "${SLO_MS:?set SLO_MS}" \
      --engine "${ENGINE:-logit}" --cycles "${CYCLES:-0}" --interval "${INTERVAL:-300}" \
      --minimum 768 --holdout 384 --every 768
    ;;
  train)
    export CUDA_VISIBLE_DEVICES=0,1
    python -m rm_decision train "$dir/train.jsonl" "$dir/logit.json"
    torchrun --standalone --nproc-per-node=2 -m rm_decision.fit "$dir/train.jsonl" "$dir/mlp.json"
    for model in logit mlp; do
      python -m rm_decision evaluate "$dir/test.jsonl" "$dir/$model.json" | tee "$dir/$model-eval.json"
      python -m rm_decision shadow "$dir/test.jsonl" "$dir/$model.json" > "$dir/$model-shadow.jsonl"
    done
    ;;
  *) echo "Usage: bash examples/a100.sh {serve0|serve1|pilot|collect|lab|auto|train}" >&2; exit 2 ;;
esac
