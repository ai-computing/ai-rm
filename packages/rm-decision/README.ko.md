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

## 자동 수집과 Decision Transformer

Linux에서 packages/rm-decision 디렉터리로 이동합니다. Python 3.11, PyTorch(CPU 2.9.1 검증),
vLLM과 전용 GPU 두 장을 준비하세요. 각 장에 들어가는 신뢰할 수 있는 로컬 모델이 필요합니다.
[논문](https://arxiv.org/abs/2106.01345)과 [공개 구조](https://github.com/kzl/decision-transformer)를
참고해 직접 만든 소형 정책입니다. 외부 상용 가중치나 게임 데이터를 사용하지 않습니다.
이 기능은 로컬 추천용 모델만 변경합니다.

    mkdir -p runs
    python -m examples.pretrain runs/init-dt.json
    python -m examples.arena runs/init-dt.json
    export MODEL_DIR=/absolute/path/to/model MODEL_ID=lab-model-rev1
    export SPEED=5000 SLO_MS=200 RUN_DIR=runs/trial-dt01
    export ENGINE=dt INITIAL=runs/init-dt.json CYCLES=9 INTERVAL=300
    bash examples/a100.sh lab

예시 숫자는 위의 사전 점검 결과에 맞추세요. BASE_PORT(기본 8000)부터 연속된 포트 두 개가 필요합니다.
lab은 두 vLLM 서버를 실행하고 최대 20분 동안 모델 준비를 확인한 뒤 auto를 실행합니다. 작업이 끝나면
직접 시작한 프로세스를 종료합니다. 이미 전용 복제본을 띄웠다면 lab 대신 auto를 쓰세요. 두 명령 모두
실제 로컬 요청을 보냅니다. 운영·공유 서버에는 사용하지 마세요. GPU 두 장은 추론에 사용하고 학습은 CPU
한 스레드로 수행합니다. CYCLES=0은 중단, 저장 한도 또는 오류까지 반복합니다. INTERVAL은 배치 사이의
대기 시간(초)입니다. ENGINE 생략 시 logit입니다. mlp와 dt는 PyTorch가 필요하며 dt에서 INITIAL을
생략하면 처음부터 학습합니다. 재시작 시 설정과 초기 가중치를 유지하세요.

    python -m rm_decision.loop --state "$RUN_DIR/auto" --status
    # 작업 중지 후 실제 채택된 회차 번호를 지정해 추천용 모델 복원
    python -m rm_decision.loop --state "$RUN_DIR/auto" --restore 1

배치당 128건과 워밍업 2건을 보내고 동시성 1·4·12를 순환합니다. 9배치 이후부터 학습 768건과 최신 평가
384건으로 첫 학습을 시도합니다. 이후 새 요청 768건마다 다시 평가합니다. 학습과 평가에 각각 성공과 위반이
최소 8건씩 필요합니다. 평가 중 오류가 있으면 보류합니다. 표본 부족 시 더 수집하세요. 최근 4096건까지 사용하고
평가 시작 전 끝나지 않은 요청은 학습에서 제외합니다. 채택 심사에 사용한 평가 구간은 다음 심사에 재사용하지
않으며 이후 학습에는 포함될 수 있습니다. 수집 오류 시 해당 배치를 버리고 대기 시간을 늘리며 연속 세 번
실패하면 종료합니다. 정상 배치만으로 전체 신뢰도를 판단하지 마세요.

기본 저장 한도는 10만 건입니다. 도달하기 전에 작업을 중지하고 상태 폴더를 보관한 후 새 폴더를 사용하세요.
SQLite에 허용된 필드와 가명 ID, 추천 결과, 평가 이력, 채택 가중치를 기록합니다. 외부 공개를 피하세요.
폴더당 한 프로세스만 기록합니다. 완료한 기록은 복구되지만 중단한 배치 요청은 다시 나갈 수 있습니다.
shadow.json은 채택한 버전으로 원자 교체하며 candidate.json에는 거부된 후보를 포함해 가장 최근의 DT
학습 결과를 저장합니다. 채택된 모델이 없으면 추천하지 않습니다.

추가 요청 없이 기존 기록을 자동으로 읽으려면 완성 파일을 고유 이름의 *.jsonl로 원자 이동하세요(파일당
64 MiB 이하). 이미 가져온 파일에는 추가 기록하지 마세요. 같은 요청 ID에 다른 값이 오면 중지합니다.
입력 방식·출처·풀·모델 버전·역할·목표값·복제본 쌍마다 상태 폴더를 분리하세요. observed 자료는 logit과
mlp만 지원합니다. DT는 고정 후보 두 개를 균등 무작위 선택한 probe 기록(propensity 0.5)이 필요합니다.

    python -m rm_decision.loop --inbox /absolute/finished --state runs/inbox1 --cycles 0 --engine logit
    python -m rm_decision.transformer later-probes.jsonl "$RUN_DIR/auto/candidate.json"

### 학습 방법과 한계

시뮬레이터에서 비용 기반 선택과 무작위 탐색을 섞어 4096단계를 생성합니다. 선택할 때마다 해당 대기열에
일이 추가됩니다. 별도 시드에서 512단계 동안 정책이 직접 선택하도록 하고 무작위·최단 대기열·혼합 시범
정책과 비교합니다. 학습은 기록된 행동을 예측하는 오프라인 방식입니다. 모델은 2층, 4헤드, 은닉 폭 32이며
8단계씩 남은 보상, 상태, 행동 순서로 읽습니다. 기한 내 성공은 1, 나머지는 0입니다. 남은 보상 합을 8로
나누어 사용하고 복제본 순서를 뒤집은 데이터도 학습합니다. 상태 토큰으로 해당 단계의 행동을 예측합니다.
추론 목표는 남은 요청 모두 성공입니다. 행동 확률은 지연 위반 확률과 다릅니다. 최근 채택한 모델을 미세조정하고
없으면 합성 초기 가중치 또는 무작위 초기화로 시작합니다. 가중치는 JSON입니다.

DT는 기록된 무작위 선택 확률로 보정한 단일 단계 보상을 비교합니다. 실제 선택과의 일치율이 25~75% 범위이고
무작위 및 기존 추천 대비 평균 개선값에서 에피소드 단위 표준오차 두 배를 뺀 값이 각각 0.005를 넘어야
채택합니다. 보수적 선별 기준이며 장기 개선이나 통계적 독립성을 보장하지 않습니다. 재생 시 이전 실제 행동을
참조하며 배치 경계와 8단계마다 이력을 초기화합니다. 시뮬레이터에서는 직접 선택한 행동을 사용합니다.
logit과 mlp는 고정 예측과 기존 모델 양쪽보다 Brier 오차가 0.005 초과 감소해야 합니다.
실제 EPP 연동과 트래픽 변경은 포함하지 않습니다. 운영 전 별도 실장비에서 기존 큐·KV·프리픽스 정책과
꼬리 지연, 오류, 판단 비용을 비교하세요.

## 라우팅 모델 선택

복제본 두 개로 시작하는 실험에는 이 패키지의 **파라미터 17,890개짜리 Decision Transformer**를
추천합니다. 두 개의 이산 행동을 각각 복제본에 대응시킵니다. 2층, 4헤드, 은닉 폭 32, 이력 8단계로
CPU에서 추천을 비교하기에 적합한 첫 후보입니다. 합성 대기열에서 사전학습한 가중치를 미세조정하세요.
[원본 구현](https://github.com/kzl/decision-transformer)과
[Hugging Face 모델](https://huggingface.co/docs/transformers/model_doc/decision_transformer)은
구조를 비교할 때 참고하세요. Hopper 보행 모델의 관측값과 연속 제어 출력은 라우팅과 다르므로
입력과 행동 변환을 새로 만들고 다시 검증해야 합니다.

### 비교 실험 재현

packages/rm-decision에서 Python 3.12와 CPU PyTorch 2.9.1, 새 파일명을 사용합니다.

    python -m examples.pretrain init-dt.json
    python -m examples.compare_seeds init-dt.json > comparison.json

[회차별 결과와 가중치 SHA-256](examples/queue-comparison.json)에 기존 예시 시드 78을 포함한
78~89의 결과를 기록했습니다. 사전학습은 76, 행동 일치도 검사는 77입니다. 동일한 가중치로 회차당
512건을 처리했고 지연 목표는 400ms입니다. 각 정책은 같은 외부 조건에서 시작하며 자기 선택에 따라
대기열이 변합니다. 무작위 정책은 환경과 난수열을 분리해 기존 예시의 수치와 다를 수 있습니다.

| 정책 | 512건당 평균 위반 건수 | 회차별 모의 p90의 평균(ms) |
|---|---:|---:|
| 무작위 | 239.33 | 694.25 |
| 최단 대기열 | 174.08 | 589.00 |
| 혼합 시범 정책 | 178.08 | 581.17 |
| 소형 DT | 164.33 | 561.92 |
| 모의 비용을 아는 규칙 | 162.25 | 558.42 |

최단 대기열과 비교해 DT의 위반 건수는 12회 중 11회, p90은 12회 모두 더 낮았습니다. 시뮬레이터의
대기 요청당 55ms 비용을 미리 아는 규칙은 두 평균 모두 DT보다 좋았습니다. 실장비에서는 학습 자료로
비용을 추정한 규칙도 함께 비교하세요. 위 수치에는 판단 시간, KV 효과, 실제 장비의 대기열 및 학습 시드에
따른 편차가 반영되지 않았습니다. 기존 EPP 대비 우위는 아직 확인되지 않았습니다.

### 후속 작업

[통합 로드맵 #82](https://github.com/ai-computing/ai-rm/issues/82)에서 추적합니다.
[A100 실험](https://github.com/ai-computing/ai-rm/issues/80)을 먼저 진행하고
[같은 조건에서 모델별로](https://github.com/ai-computing/ai-rm/issues/81) CPU 판단 시간 p99, 오류,
목표 위반, 처리량과 꼬리 지연을 비교합니다. 이력을 제거했을 때 성능이 낮아지고 지연 예산에 여유가 있을
경우에만 4층·4헤드·은닉 폭 64·이력 16단계 후보를 검토합니다.
[실제 요청 연동](https://github.com/ai-computing/ai-rm/issues/79) 단계에서도 기존 EPP가 요청을 보냅니다.
