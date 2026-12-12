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

## Automatic collection and Decision Transformer

Run from packages/rm-decision on Linux with Python 3.11, PyTorch (tested with 2.9.1 CPU), vLLM
and a trusted local model fitting on each of two dedicated GPUs. See the A100 prerequisites above.
This is our small, independently trained policy based on the [Decision Transformer paper](https://arxiv.org/abs/2106.01345)
and [reference architecture](https://github.com/kzl/decision-transformer). No proprietary weights or game data.
This experimental worker changes only a local shadow checkpoint.

    mkdir -p runs
    python -m examples.pretrain runs/init-dt.json
    python -m examples.arena runs/init-dt.json
    export MODEL_DIR=/absolute/path/to/model MODEL_ID=lab-model-rev1
    export SPEED=5000 SLO_MS=200 RUN_DIR=runs/trial-dt01
    export ENGINE=dt INITIAL=runs/init-dt.json CYCLES=9 INTERVAL=300
    bash examples/a100.sh lab

Replace sample values with your pilot settings. Use an unused consecutive port pair (BASE_PORT defaults
to 8000). Lab launches two vLLM children, waits up to 20 min for model discovery, then runs auto.
It stops its children when the worker exits. For existing dedicated replicas use the auto subcommand
instead. Both send real loopback traffic. The GPUs stay dedicated to inference. The learner uses one
CPU thread. CYCLES=0 repeats until interrupted, capacity or failure. INTERVAL is seconds after a batch.
Default automatic engine without ENGINE is logit. mlp and dt require PyTorch. INITIAL is optional for dt.
Use the same configuration to resume. Never point this at shared or production endpoints.

    python -m rm_decision.loop --state "$RUN_DIR/auto" --status
    # With the worker stopped, restore a previously promoted round by its actual ID:
    python -m rm_decision.loop --state "$RUN_DIR/auto" --restore 1

The wrapper cycles concurrency 1/4/12, 128 probes plus two warmups per batch. First possible fit after
9 batches (768 earlier completions, 384 later requests). Reconsider after 768 fresh starts. At least
8 successes and misses per split, no errors in holdout. Extend collection if classes are sparse.
A rolling 4096-row training window excludes requests unfinished at test start. Each attempted promotion
consumes its test interval. No holdout is reused for another promotion test. Later training may use old tests.
Probe errors discard the batch, back off and stop after three consecutive failures. Do not infer reliability
from successful batches alone. The default limit is 100000 stored requests. Stop and archive the state
directory before starting a new one. Keep state private and outside source control. The local SQLite ledger
stores allowed fields, pseudonymous IDs, shadow predictions, evaluation history and promoted weights. Use
one writer per directory. Committed state survives restarts. An interrupted batch can be sent again.
shadow.json is regenerated atomically from the active version. candidate.json is the latest DT attempt,
including rejected ones. No active model means no recommendation.

To ingest completed immutable files without sending probes, atomically rename trusted files to unique
*.jsonl names (up to 64 MiB each). Input must follow the trace contract above. Use separate directories per
mode, source, pool, model revision, role, SLO and replica pair. Never append to imported files. Duplicate
IDs with changed data stop import. The observed source supports logit/MLP only. DT requires two fixed
eligible replicas and uniform probe logs with propensity 0.5. Offline results are not native EPP traffic.

    python -m rm_decision.loop --inbox /absolute/finished --state runs/inbox1 --cycles 0 --engine logit
    python -m rm_decision.transformer later-probes.jsonl "$RUN_DIR/auto/candidate.json"

### Policy and evaluation limits

The toy simulator generates 4096 steps from a mixture of a cost-aware demonstrator and random exploration.
Each action adds work to its queue. The arena closes the loop for 512 steps on another seed. Compare with
random, shortest queue and the mixed demonstrator. This is offline sequence modeling, without online RL.
A two-layer, four-head causal transformer (width 32) consumes eight-step episodes of return-to-go, state,
action. Reward is one for meeting the deadline and zero otherwise. Training sums remaining rewards divided
by eight, mirrors endpoint order and predicts the logged action from the state token. Inference sets the
goal to all remaining deadlines met. Never interpret action probabilities as SLO probabilities. The learner
fine-tunes the last promoted model or initializes from the synthetic seed (otherwise from scratch). The JSON
checkpoint has no executable code. Review input provenance. External pretrained weights are not required.

DT promotion uses paired one-step inverse propensity estimates with centered rewards against uniform
choice and the current shadow policy. At least 25% and at most 75% of actions must match. Mean gain minus
two episode-level standard errors must beat 0.005 against each comparator. This is a heuristic screen.
It cannot establish closed-loop value, independence across requests or production improvement.
History uses logged past actions, reset each replay batch and every eight steps. The arena uses its own
actions. Logit and MLP require Brier improvement above 0.005 against both prior and incumbent.
Before live use, validate on separate hardware runs against native queue/KV/prefix routing, including
tail latency, errors and overhead. No production authorizations, traffic switching or EPP hooks are added.

## Selecting a routing model

Start the two-replica lab with the **17,890-parameter Decision Transformer** in this package.
Its two discrete actions map to the two fixed replicas. The two layers, four heads, width 32
and eight-step history keep the initial comparison small enough for CPU shadow experiments.
Use the synthetic queue checkpoint to initialize fine-tuning. The
[original implementation](https://github.com/kzl/decision-transformer) and
[Hugging Face model](https://huggingface.co/docs/transformers/model_doc/decision_transformer)
are useful references. A Hopper locomotion checkpoint uses unrelated observations and continuous
control outputs. It would need new input and action mappings and a fresh validation study.

### Reproduce the comparison

From packages/rm-decision with PyTorch CPU 2.9.1 and Python 3.12, using fresh filenames:

    python -m examples.pretrain init-dt.json
    python -m examples.compare_seeds init-dt.json > comparison.json

[Recorded trials and checkpoint SHA-256](examples/queue-comparison.json) cover seeds 78–89,
including the original example seed 78. Training used seed 76 and the agreement check used 77.
One fixed checkpoint, 512 decisions per seed, 400 ms deadline. Each policy sees the same
external draws within a seed and changes its own queue. The random policy now has a separate
random stream, so its earlier single-seed result can differ. Lower is better.

| Policy | Mean misses per 512 | Mean simulated p90 (ms) |
|---|---:|---:|
| Random | 239.33 | 694.25 |
| Shortest queue | 174.08 | 589.00 |
| Mixed demonstrator | 178.08 | 581.17 |
| Compact DT | 164.33 | 561.92 |
| Known simulator cost | 162.25 | 558.42 |

The DT had fewer misses in 11 of 12 comparisons with shortest queue and lower p90 in all 12.
The rule with privileged knowledge of the simulator's 55 ms queue coefficient beat the DT on
both means. Include a cost rule calibrated from training data in the hardware study.
These are averages of per-seed percentiles and counts. They exclude scorer runtime, KV effects,
real queues and training-seed uncertainty. They do not establish superiority to native EPP.

### Work queue

Track [#82](https://github.com/ai-computing/ai-rm/issues/82).
Start with [paired A100 trials](https://github.com/ai-computing/ai-rm/issues/80).
[Compare models](https://github.com/ai-computing/ai-rm/issues/81) using the same eligible endpoints
and outcomes. Measure CPU p99 scoring cost, errors, SLO misses, throughput and tail latency.
Test a wider 4-layer, 4-head, width-64, 16-step model only if removing history hurts and the
latency budget permits it. Keep native routing authoritative during
[shadow integration](https://github.com/ai-computing/ai-rm/issues/79).
