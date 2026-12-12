# 제조사 가속기 플러그인 예제 · v0.1

[English](README.md) · [AI-RM](../../README.ko.md)

이 디렉터리에서 Python 3.9 이상 가상환경을 사용하세요. 플러그인은 로컬 코드를 실행하므로 신뢰하는 패키지만 설치하세요.

    python -m pip install "rm-core @ git+https://github.com/ai-computing/rm-core@v0.1.2"
    python -m pip install . pytest
    python -m pytest -q test_export.py
    AIRM_EXAMPLE_FIXTURE=1 python export.py --provider example-device --kind other.ExampleV1 --resource example.org/card --tenant team-a=1 --tenant team-b=3

예제는 모의 장치 4개를 반환합니다. 출력물을 실제 배포하지 마세요. 환경변수가 없으면 빈 목록과 종료 코드 3(SKIP)을
반환합니다. 배포 패키지, 모듈, 진입점 이름을 변경하고 discover()에서 로컬 드라이버로 장치를 조회하세요.
실제 노드명과 고정된 node/vendor:index ID, 지원되는 제조사 값(신규 제조사는 other)을 사용하고 모르는 성능값은
생략합니다. 장치 부재, 재시작 시 ID 유지, AcceleratorProfile 왕복 변환을 장비마다 점검하세요.

도구는 Kubernetes List만 출력합니다. 해당 종류 전용 확장 리소스가 실제 장치 플러그인과 일치하는지 확인하세요.
소문자 DNS 라벨을 사용하고 한 공급자가 탐지한 로컬 장치 수를 기준으로 합계를 검사합니다. ResourceQuota는
기존 네임스페이스별로 클러스터 전체의 해당 자원 요청 합계를 제한합니다. 기존 할당량, 사용량, 여유분을 확인하고
노드별로 중복 적용하지 마세요. 누락된 네임스페이스는 이 정책의 제한을 받지 않습니다. 장치 예약, 공정성,
노드 제한, 상태 검사는 별도입니다. 이 예제는 탐색용이며 런타임, 컴파일러, 관측 기능은 별도로 연동합니다.
