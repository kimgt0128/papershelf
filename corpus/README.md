# 실험용 arXiv 논문

`pilot-20`에는 서로 다른 논문 20편이 있다. 예제 논문 1편과 분산 컴퓨팅·성능 평가 분야의 논문 19편을 골랐다. `pilot-100`의 앞 20편은 `pilot-20`과 동일하고, 뒤에는 서로 다른 논문 80편을 더했다. 추가 논문은 2025년 9월 arXiv [cs.DC](https://arxiv.org/list/cs.DC/2025-09)와 [cs.PF](https://arxiv.org/list/cs.PF/2025-09) 목록에서 HTML 본문을 제공하는 논문 중 고른 표본이다. 두 묶음을 비교할 때는 앞 20편이 겹친다는 점을 고려한다.

저장소 루트에서 필요한 묶음을 내려받는다.

```sh
python3 scripts/fetch_corpus.py corpus/pilot-20
python3 scripts/fetch_corpus.py corpus/pilot-100 --reuse-shard corpus/pilot-20
```

`manifest.txt`에는 처리 순서대로 버전을 포함한 arXiv ID가 들어 있다. `inventory.csv`에는 제목, 원문 URL, HTML 바이트 수, SHA-256을 기록한다. 스크립트는 이미 받은 파일을 재사용하고 파일이 없을 때만 원문을 하나씩 요청한다. 내려받기가 중단되면 같은 명령으로 이어받는다. 기존 인벤토리와 파일 해시가 다르면 해당 논문의 ID를 출력하고 종료한다. 다른 시점에 arXiv가 같은 논문의 HTML을 새로 렌더링해도 바이트가 달라질 수 있다.

`pilot-20/queries.json`에는 논문 10편에서 한 문항씩 고른 영어 질문, 실제 `PaperHtmlParser`로 확인한 정답 단락 ID와 근거 구절이 있다. 첫 문항은 `evaluation/demo.json`의 예제다. `scripts/evaluate.py --gold corpus/pilot-20/queries.json`으로 해당 논문을 지정하는 근거 검색을 평가할 수 있다. 이 소규모 수작업 질문셋은 검색 동작과 품질 회귀를 점검하는 용도다.

원문은 각 논문의 공개 HTML 페이지에서 받아 로컬에 보관한다. 원문 재배포 조건은 논문별 arXiv 초록 페이지의 라이선스에서 확인한다.
