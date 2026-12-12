# rm-decision · Open routing model v0.1

[한국어](README.ko.md) · [BSD-3-Clause](LICENSE)

Local shadow decisions for one pool, model revision and serving role. Source, synthetic generator
and demo weights are BSD-3-Clause. No external decision API, custom router binary or live mutation.
Python 3.9+ suffices for training the logistic model and scoring either JSON model. From this directory:

    python examples/generate.py runs/demo
    python -m rm_decision train runs/demo/train.jsonl runs/demo/logit.json
    python -m rm_decision evaluate runs/demo/test.jsonl runs/demo/logit.json
    python -m rm_decision shadow examples/request.jsonl rm_decision/demo-mlp.json

Use fresh output paths. Install with pip install . for the rm-decision CLI. Run python -m pytest -q tests.
For the neural model install PyTorch in a separate environment. To reproduce the demo with CPU PyTorch 2.9.1:

    OMP_NUM_THREADS=1 torchrun --standalone --nproc-per-node=2 -m rm_decision.fit runs/demo/train.jsonl runs/demo/mlp.json --device cpu

## Single machine with two dedicated A100 GPUs

Use an isolated host with two free GPUs, a trusted local causal LM fitting on **each** device with
4096 context, and a compatible vLLM build. Use separate serving and training environments if needed.
No model is downloaded by these scripts. Replace model directory and revision alias. Export these settings
in each terminal. SPEED is a fixed single-replica prefill reference in tokens/s, measured before the run.
SLO_MS is a fixed client first-text deadline. Values below are examples, not measured specifications.

    export MODEL_DIR=/path/to/local/model MODEL_ID=lab-model-rev1
    export SPEED=5000 SLO_MS=200 BASE_PORT=8000 RUN_DIR=runs/trial01
    bash examples/a100.sh serve0    # terminal 1
    bash examples/a100.sh serve1    # terminal 2
    bash examples/a100.sh pilot     # terminal 3 after both replicas are ready
    bash examples/a100.sh collect   # terminal 3 after reviewing pilot
    # Stop both foreground vLLM servers. Check nvidia-smi and activate a CUDA PyTorch environment.
    bash examples/a100.sh train

Use two consecutive unused loopback ports. The collector sends real synthetic load directly to the replicas,
bypassing llm-d. It requires /tokenize, /metrics and streaming /v1/completions. Verify one engine per server,
that both serve the same revision and that prefix caching is off. Check the pilot for errors and realistic
latency. Keep the deadline fixed through training and test. With only one outcome class collect a wider load
range before fitting. Never tune on test outcomes. Use a new RUN_DIR per trial. Store driver, vLLM, model,
GPU and workload versions alongside each run.

The pilot sends 32 probes. Collection runs concurrency 1, 4 and 12 with independent random choices,
128–2048 token inputs, 32 generated tokens and two warmups per invocation. Defaults yield 3072 training
and 768 later test requests. TRAIN_N and TEST_N override per-level counts. Errors produce a nonzero exit.
Inspect partial traces before reuse. Measurements include client and streaming overhead. Repeated prompts
and polling gauges have limitations under load. Stale samples stop collection. Training uses a single-host
two-rank NCCL job and checks the exported neural network against PyTorch. The entire dataset fits in each
worker for these small experiments. One CPU or GPU may be faster for a small model.

## Trace and model card

See [one JSONL row](examples/request.jsonl). Use unique pseudonymous IDs. No prompts, completions or
credentials are required. Each ai-rm/routing/v1 event carries source (synthetic, probe, observed), pool,
model revision, role (serve/decode), request ID, epoch milliseconds, input length, deadline, selected ID
and pre-choice candidates. Eligible candidates require a sample timestamp, queue and running counts,
KV fraction in [0,1], reusable prefix tokens and positive prefill tokens/s. Derive eligibility from native
filters. File locality does not establish KV reuse. Log the selected endpoint, completion timestamp, status
(ok/error) and first nonempty text latency in outcome. Omit outcome at prediction. Never infer missing labels.
An observed EPP trace needs a request-level join. Aggregated Prometheus or rm-bench summaries are insufficient.

Both models learn P(error or client TTFT above SLO) on selected endpoints. Features include log queue,
log active count, KV pressure, log uncached prefill time relative to budget and prefix fraction. The baseline
uses L2 logistic regression. The MLP uses 32 ReLU units and binary cross entropy. No calibration guarantee.
Weights and feature order are readable JSON. Scores are comparable within the trained scope only. Missing,
inconsistent or older than 2 s metrics cause abstention. A risk reduction above 0.05 recommends a different
eligible endpoint, otherwise retain the original. Keep native routing on any error or abstention.
The CLI never sends a request to the recommended endpoint.

Use later requests after the last training outcome. Brier is mean squared prediction error on scored logged
actions (lower is better). Compare with the training miss rate as constant prediction. The synthetic fixture
gives about 0.142 logistic, 0.078 MLP, 0.243 constant. These are simulator checks only. Disagreements are
not wins. For two uniform probes only, replay reports misses where the independently ranked top candidate
matched the sampled action. This excludes the margin rule and does not simulate future queue feedback.

## Qualification plan

1. Collect independent A100 trials, audit missing samples, load mix, class balance and per-load calibration.
2. Join actual native EPP choices to measured outcomes, train a separate observed model, and run shadow-only.
3. Compare queue/KV/prefix baselines under controlled load including scorer overhead, TTFT p99, TPOT,
   errors and throughput. Test drift, overload and fallback. Require review before any traffic changes.
4. Repeat on heterogeneous devices and real prefix telemetry. Treat placement and prefetch as separate targets.
