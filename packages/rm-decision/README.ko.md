# rm-decision · 공개 라우팅 모델 v0.1

[English](README.md) · [BSD-3-Clause](LICENSE)

외부 API 없이 한 풀·모델 버전·서빙 역할의 후보를 비교합니다. 코드, 합성 데이터 생성기와 예제 가중치는
BSD-3-Clause로 제공합니다. 기존 트래픽은 그대로 둡니다. Python 3.9 이상에서 이 폴더로 이동하세요.

    python examples/generate.py runs/demo
    python -m rm_decision train runs/demo/train.jsonl runs/demo/logit.json
    python -m rm_decision evaluate runs/demo/test.jsonl runs/demo/logit.json
    python -m rm_decision shadow examples/request.jsonl rm_decision/demo-mlp.json

출력에는 새 경로를 사용하세요. pip install . 로 CLI를 설치하고 python -m pytest -q tests 로 검증합니다.
로지스틱 회귀 학습과 두 모델의 추론은 표준 라이브러리만 사용합니다. CPU PyTorch 2.9.1로 신경망을 재현하려면 아래처럼 실행합니다.

    OMP_NUM_THREADS=1 torchrun --standalone --nproc-per-node=2 -m rm_decision.fit runs/demo/train.jsonl runs/demo/mlp.json --device cpu

## A100 두 장이 있는 단일 서버

다른 서비스가 사용하지 않는 GPU 두 장과 호환 vLLM을 준비하세요. 컨텍스트 4096으로 GPU 한 장에
들어가는 동일한 로컬 모델을 각각 실행합니다. 이 도구에서 모델을 내려받지 않습니다. 세 터미널에서 같은
환경변수를 설정하세요. MODEL_DIR과 MODEL_ID는 실제 경로와 버전별 별칭으로 바꿔야 합니다.
SPEED는 실험 전에 측정한 복제본당 프리필 처리량(토큰/초), SLO_MS는 첫 텍스트까지의 지연 목표입니다.
아래 숫자는 예시입니다.

    export MODEL_DIR=/path/to/local/model MODEL_ID=lab-model-rev1
    export SPEED=5000 SLO_MS=200 BASE_PORT=8000 RUN_DIR=runs/trial01
    bash examples/a100.sh serve0    # 터미널 1
    bash examples/a100.sh serve1    # 터미널 2
    bash examples/a100.sh pilot     # 두 서버가 준비되면 터미널 3
    bash examples/a100.sh collect   # 점검 결과를 검토한 뒤 터미널 3
    # 터미널 1, 2에서 vLLM을 각각 중지하고 nvidia-smi로 메모리 반환 확인 후 CUDA PyTorch 환경 활성화
    bash examples/a100.sh train

비어 있는 연속 로컬 포트 두 개를 사용하세요. llm-d를 거치지 않고 두 복제본에 직접 부하를 보냅니다.
서버당 엔진 한 개, 동일 모델 버전, 프리픽스 캐시 비활성화, /tokenize, /metrics, 스트리밍 /v1/completions
지원을 확인하세요. 점검 32건의 오류와 지연 분포를 먼저 확인합니다. 목표값은 학습·평가 동안 고정하고
성공 또는 실패만 수집되면 부하 범위를 넓히세요. 평가 결과에 맞춰 목표를 바꾸지 마세요. 실험별 RUN_DIR을
분리하고 드라이버, vLLM, 모델, GPU, 부하 설정을 기록하세요.

동시성 1·4·12에서 입력 128~2048토큰, 출력 32토큰으로 양쪽 중 하나를 균등 무작위 선택합니다.
실행별 워밍업 2건은 제외합니다. 기본 학습 3072건과 이후 평가 768건을 수집합니다. TRAIN_N과 TEST_N으로
동시성별 수량을 변경할 수 있습니다. 오류 종료 시 부분 파일을 점검하세요. 클라이언트와 스트리밍 지연도
포함합니다. 반복 입력 및 메트릭 조회 주기가 결과에 영향을 줍니다. 오래된 관측값은 수집을 중단합니다.
신경망 학습은 단일 서버의 NCCL 프로세스 두 개를 사용하고 JSON 추론값을 PyTorch와 대조합니다.
전체 데이터를 각 프로세스에 올립니다. 모델이 작아 CPU나 GPU 한 장이 더 빠를 수도 있습니다.

## 데이터 형식과 모델 카드

[JSONL 예제](examples/request.jsonl)의 식별자는 고유한 가명을 쓰세요. 프롬프트·응답 본문·인증 정보는
필요 없습니다. ai-rm/routing/v1은 출처(synthetic, probe, observed), 풀, 모델 버전, 역할(serve/decode),
요청 ID, 시각(유닉스 ms), 입력 길이, 지연 목표, 선택한 ID, 선택 직전의 후보를 기록합니다.
기존 필터가 허용한 후보에 관측 시각, 대기·실행 요청 수, KV 사용률(0~1), 재사용 가능한 프리픽스 토큰 수,
프리필 속도를 넣습니다. 모델 파일 캐시와 KV 재사용을 구분하세요. outcome에는 선택한 엔드포인트,
종료 시각, 상태(ok/error), 첫 비어 있지 않은 텍스트까지의 지연을 넣습니다. 추론 시 outcome은 생략합니다.
실제 EPP 선택과 결과를 요청별로 결합해야 하며 집계 지표만으로는 학습할 수 없습니다.

선택된 장치의 오류 또는 지연 목표 위반 위험을 예측합니다. 대기·실행 수의 로그 변환, KV 사용률,
목표 대비 미캐시 입력 처리 시간의 로그 변환, 프리픽스 비율을 씁니다. L2 로지스틱 회귀와 ReLU 32개를
쓰는 신경망(이진 교차 엔트로피)을 제공합니다. 확률 보정은 검증 전입니다. JSON에 가중치와 특성 순서를
공개합니다. 학습 범위가 다르거나 메트릭이 누락·불일치하거나 2초를 초과하면 추천을 보류합니다.
예측 위험이 0.05보다 더 낮아질 때만 다른 후보를 추천합니다. 오류 시 기존 라우팅을 유지하세요.

학습 결과가 모두 도착한 뒤의 요청으로 평가합니다. Brier는 기록된 선택에 대한 평균 제곱 예측 오차입니다.
낮을수록 좋습니다. 합성 예제는 학습 위반율 고정 예측 0.243, 회귀 0.142, 신경망 0.078입니다.
실장비 효과를 의미하지 않습니다. 선택 불일치가 곧 개선은 아닙니다. 균등 무작위 실험에서는 독립적인
최저 위험 후보가 실제 선택과 일치한 건의 위반율도 표시합니다. 0.05 기준이나 미래 대기열 변화는 반영하지 않습니다.

## 후속 검증 계획

1. A100 실험을 반복해 누락, 부하별 표본·성공·실패 분포와 예측 확률의 신뢰성을 확인합니다.
2. 실제 EPP 선택과 결과를 결합해 observed 모델을 별도로 학습하고 추천만 기록합니다.
3. 동일 부하에서 기존 큐·KV·프리픽스 정책과 비교합니다. 판단 비용, TTFT p99, TPOT, 오류, 처리량,
   과부하 및 장애 시 복귀를 검증하고 검토 후에만 트래픽을 변경합니다.
4. 이기종 가속기 및 실제 프리픽스 환경에서 반복합니다. 배치와 사전 적재는 별도 학습 목표로 다룹니다.
