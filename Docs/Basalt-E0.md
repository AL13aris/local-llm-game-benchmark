# Basalt 추가 실험 실행

이 실행기는 기존 E0 프롬프트와 `run_condition.py`의 HTTP/SSE 시간 측정·응답 검증을 재사용한다. Unreal은 실행하지 않는다. 원본 모델이나 llama.cpp를 새로 실행하지 않고 현재 설치된 Basalt + Orca NVFP4 구성만 측정한다. 따라서 결과는 엔진만의 인과적 성능 차이나 게임 동시 실행 성능을 입증하지 않는다.

1. Unreal/Benchmark와 기존 Basalt·llama.cpp 서버를 종료한다. 다른 GPU 작업도 끝낸다.
2. `Basalt-Smoke.bat`을 실행한다. 워밍업 3회와 확인 요청 4회를 보낸다.
3. 성공 후 `Basalt-100.bat`을 실행한다. 워밍업 3회와 Fetch 50회·Sell 50회를 보낸다. 확인용 결과와 본측정은 별도 폴더에 저장한다.

Python 표준 라이브러리만 필요하다. 기본 설치는 `D:\AISystem\Basalt`, Basalt 0.3.2이며 기존 설정 파일을 복사해 사용한다. 별도 서버는 127.0.0.1:8082에서 열고 실행기가 만든 서버만 종료한다. 일상용 설정과 모델 파일을 변경하지 않는다. 원격 공유는 설정하지 않는다.

현재 context, KV, prefill, expert cache, MTP 설정을 유지한다. vision과 프롬프트/대화 캐시는 끈다. temperature, 출력 200토큰 한도, 반복 페널티, 프롬프트와 시드는 기존 export에서 읽는다. GBNF는 Basalt strict JSON Schema로 변환하고 동일한 고정 필드·한국어 문자 범위·10~120자 조건을 다시 검사한다. JSON 직렬화나 토크나이저는 기존 런타임과 같다고 가정하지 않는다. thinking은 끄고 실제 reasoning 출력과 캐시 재사용을 검사한다. 15 TPS 사전 탈락 기준은 적용하지 않는다.

실패 시 최대 한 번 재시도하며 시드에 10000을 더한다. 요청당 각 시도 제한은 120초이고, 재시도 전 idle 확인에도 최대 120초가 걸릴 수 있다. 워밍업 실패·환경 위반·캐시/사고 출력 위반은 실행을 중단한다. 중단 결과는 완료된 100회 실험으로 취급하면 안 된다.

결과 위치는 `결과/6_Basalt추가실험/<시간_모드_ID>`이다.

- `manifest.json`: 설정, 파일 식별 정보, 실행 완료 여부. 132 GB 모델 전체 해시는 계산하지 않으며 크기/수정 시각만 기록한다.
- `summary.json`: 완료/실패 수, 5초 내 성공률, 성공 요청의 준비시간·TTFT·서버 TPS 평균/중앙값/p95, 측정 구간 자원 사용량.
- `requests.csv`, `requests.jsonl`, `attempts.jsonl`, `raw/`: 실패·재시도·원문을 포함한 기록.
- `resources.jsonl`: 0.5초 목표 간격으로 GPU 전체 장치 메모리와 자체 서버 프로세스들의 working set을 측정한다. 프로세스 working set 합계는 공유 페이지가 중복될 수 있고, GPU 메모리는 Basalt만의 값이 아니다. 최대치는 샘플 최대값이다.
- `dialogue_to_judge.csv`, `dialogue_judge_prompt.txt`: 기존 두 기준 평가에 사용할 CSV와 지시문. 자동으로 외부 평가자에게 전송하지 않는다.
- `researcher.csv`: 연구자의 최종 한국어정상/의뢰방향 O/X. GPT/Claude를 참고할 수 있지만 최종 두 칸은 연구자가 기록한다. 재집계해도 입력을 덮어쓰지 않는다.

연구자 판정 후 다음 명령으로 다시 집계한다.

```powershell
python -X utf8 Tools/run_basalt_e0.py --summarize "결과/6_Basalt추가실험/해당실행폴더"
```

품질 평가가 미완료이면 품질 통과율 및 ‘품질 통과이면서 5초 이내’ 비율은 null이다. 실패 요청은 비율 분모에 남긴다. 준비시간은 재시도와 클라이언트 검증을 포함한다. TTFT와 TPS는 성공한 마지막 시도 기준이며 서버가 반환하지 않는 지표는 null이다. 로딩과 워밍업은 준비시간에 포함하지 않는다. 실패 시간은 원시 기록에서 확인하며 성공 요청 시간 분포와 혼합하지 않는다.

원본 태스크의 경로와 SHA-256은 `Config/BasaltE0/provenance.json`에 보존한다. 기존 본실험 결과와 병합 스크립트는 변경하지 않는다.
