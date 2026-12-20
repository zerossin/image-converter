# 이미지 변환기 복구용 Compose

이 구성은 기존에 검증한 이미지를 루프백에만 연결한다. 저장소 루트의 개발용 Compose와 합치지 않는다.
새 기기에서는 다음 네 값을 운영 기록과 대조한 뒤 배포 도구에 제공한다.

- `IMAGE_CONVERTER_PROJECT`는 기존 Compose 프로젝트 이름이다.
- `IMAGE_CONVERTER_PORT`는 기존 프록시가 사용하는 로컬 포트 번호다.
- `IMAGE_CONVERTER_DIGEST_HEX`는 해당 커밋의 발행 기록과 레지스트리에서 확인한 SHA-256 다이제스트의 소문자 64자리다.
- `IMAGE_CONVERTER_SESSION_KEY_PATH`는 기존 세션 키 파일의 절대 경로다. 앱 사용자에게 읽기 전용으로 제공한다. 키를 다시 생성하거나 경로와 값을 Git에 넣지 않는다.

아래 명령은 구성만 검사한다. 이미지가 미리 준비되어 있어야 하며 자동으로 가져오지 않는다.

    docker compose --env-file /dev/null -f deploy/compose.loopback.yaml config --quiet

이미지 식별자와 기존 세션 연결을 대조하고 변환 결과와 원복을 확인하기 전에는 공개 경로를 바꾸지 않는다.
