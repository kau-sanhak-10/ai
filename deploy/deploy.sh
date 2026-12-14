#!/usr/bin/env bash
# EC2 ilro-ai에서 실행 (GitHub Actions → SSM, root 권한)
# 새 이미지로 AI 컨테이너를 바꾸고, /health가 90초 안에 200이 안 되면 직전 이미지·설정으로 되돌림
# 사용: deploy.sh <dev|prod> <ECR 이미지 주소:태그>
set -euo pipefail
umask 077

ENV_NAME="${1:?dev 또는 prod}"
IMAGE="${2:?이미지 주소}"
REGION=ap-northeast-2
# 사진 모델(YOLO·OCR)은 이미지에 안 넣고 EC2 폴더를 읽기 전용으로 연결
MODELS_DIR=/home/ec2-user/models

# 컨테이너 이름은 수동으로 띄우던 이름 그대로 (첫 CD 배포가 그 자리를 교체)
case "$ENV_NAME" in
  dev)  NAME=ilro-ai;      PORT=8000; MEMORY=1.5g ;;
  prod) NAME=ilro-ai-prod; PORT=8001; MEMORY=1.8g ;;
  *) echo "알 수 없는 환경: $ENV_NAME" >&2; exit 2 ;;
esac

# ENV_FILE = 지금 떠 있는 컨테이너의 설정 (배포가 성공했을 때만 바뀜)
# NEW_FILE = 이번 배포에 쓸 새 설정 (실패하면 버림)
ENV_FILE="/run/ilro-ai/$ENV_NAME.env"
NEW_FILE="$ENV_FILE.new"

# 같은 환경 배포가 동시에 돌지 않게 (먼저 온 배포가 끝날 때까지 대기)
mkdir -p /run/ilro-ai
exec 9>"/run/ilro-ai/deploy-$ENV_NAME.lock"
flock 9

# 1. 새 설정: Parameter Store /ilro-ai/<환경>/ → env 파일 (메모리 폴더, root만 읽기)
aws ssm get-parameters-by-path --path "/ilro-ai/$ENV_NAME" --with-decryption --region "$REGION" \
  --query 'Parameters[].[Name,Value]' --output text \
  | sed "s#^/ilro-ai/$ENV_NAME/##; s#\t#=#" > "$NEW_FILE"

# 환경과 APP_ENV가 다르면(예: prod에 dev 설정) 컨테이너를 건드리기 전에 중단
if ! grep -qx "APP_ENV=$ENV_NAME" "$NEW_FILE"; then
  echo "Parameter Store /ilro-ai/$ENV_NAME/APP_ENV 값이 $ENV_NAME이 아님" >&2
  rm -f "$NEW_FILE"
  exit 1
fi

# 2. 새 이미지 받기
aws ecr get-login-password --region "$REGION" \
  | docker login --username AWS --password-stdin "${IMAGE%%/*}"

# 새 레이어를 풀 공간이 필요하므로 pull 전에 Dev의 이전 배포본만 정리한다.
# 사용 중(중지된 컨테이너 포함)이 아닌 최신 1개도 복구용으로 보관한다.
cleanup_dev_images() {
  local repo=${IMAGE%:*} images row ref used kept=0
  [[ $ENV_NAME == dev && $repo == */ilro-ai && ${IMAGE##*:} =~ ^dev-[0-9a-f]{40}$ ]] || return 0
  images=$(docker image ls --filter "reference=$repo:dev-*" \
    --format '{{.CreatedAt}} {{.Repository}}:{{.Tag}}' | LC_ALL=C sort -r) || return 1
  while IFS= read -r row; do
    ref=${row##* }
    [[ ${ref%:*} == "$repo" && ${ref##*:} =~ ^dev-[0-9a-f]{40}$ && $ref != "$IMAGE" ]] || continue
    used=$(docker ps -aq --filter "ancestor=$ref") || return 1
    [[ -z $used ]] || continue
    if (( ! kept )); then
      kept=1
      continue
    fi
    docker image rm --no-prune "$ref" >/dev/null
    echo "이전 Dev 이미지 정리 완료: ${ref##*:}"
  done <<< "$images"
}
if [[ $ENV_NAME == dev ]]; then
  docker_root=$(docker info --format '{{.DockerRootDir}}')
  df -Pm "$docker_root"
  cleanup_dev_images
  df -Pm "$docker_root"
fi
docker pull "$IMAGE"

# 3. 롤백 준비: 지금 떠 있는 이미지와 그 설정 (처음 배포면 둘 다 없음)
PREV_IMAGE=$(docker inspect --format '{{.Config.Image}}' "$NAME" 2>/dev/null || true)
# 설정 파일이 없으면(첫 CD 배포, 재부팅으로 /run 비워짐) 떠 있는 컨테이너에서 설정을 꺼내 둠
if [ -n "$PREV_IMAGE" ] && [ ! -f "$ENV_FILE" ]; then
  docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$NAME" | grep . > "$ENV_FILE"
  echo "이전 설정 파일이 없어 떠 있는 $NAME 컨테이너에서 복구함"
fi
DEPLOYED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
# 롤백할 때 쓸 이전 배포 시각 (롤백된 컨테이너에 실패한 배포의 시각이 들어가지 않게)
PREV_DEPLOYED_AT=""
if [ -n "$PREV_IMAGE" ]; then
  PREV_DEPLOYED_AT=$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$NAME" \
    | sed -n 's/^DEPLOYED_AT=//p')
  # 수동으로 띄운 컨테이너라 배포 시각이 없으면 컨테이너 생성 시각으로 대신함 (지금 시각은 X)
  if [ -z "$PREV_DEPLOYED_AT" ]; then
    PREV_DEPLOYED_AT=$(date -u -d "$(docker inspect --format '{{.Created}}' "$NAME")" +%Y-%m-%dT%H:%M:%SZ)
    echo "이전 컨테이너에 DEPLOYED_AT 없음: 생성 시각 $PREV_DEPLOYED_AT 사용"
  fi
fi

# $1 이미지, $2 env 파일, $3 배포 시각 (DEPLOYED_AT·RULES_DEPLOYED_AT)
start() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  # 로그는 서버 디스크에 (파일 10MB × 3개까지만 보관)
  docker run -d --name "$NAME" --restart unless-stopped -p "$PORT:8000" \
    --memory "$MEMORY" \
    -v "$MODELS_DIR:/models:ro" \
    --log-opt max-size=10m --log-opt max-file=3 \
    -e DEPLOYED_AT="$3" -e RULES_DEPLOYED_AT="$3" \
    --env-file "$2" "$1" >/dev/null
}

# 3초마다, 요청 하나는 최대 5초, 전체 90초
healthy() {
  local deadline=$((SECONDS + 90))
  while (( SECONDS < deadline )); do
    curl -fsS --max-time 5 "http://localhost:$PORT/health" >/dev/null 2>&1 && return 0
    sleep 3
  done
  return 1
}

# 4. 교체 → health 확인
echo "배포: $NAME ← $IMAGE (이전: ${PREV_IMAGE:-없음})"
if start "$IMAGE" "$NEW_FILE" "$DEPLOYED_AT" && healthy; then
  mv "$NEW_FILE" "$ENV_FILE"  # 성공했을 때만 새 설정을 "지금 설정"으로
  echo "성공: $NAME 정상"
  # 운영 배포의 기존 정책은 유지한다. Dev는 위에서 해당 저장소의 태그만 정리한다.
  if [[ $ENV_NAME == prod ]]; then
    docker image prune -af --filter "until=168h" >/dev/null || true
  fi
  exit 0
fi

# 5. 실패 → 로그 남기고, 이전 컨테이너가 있었으면 직전 이미지·설정으로 되돌림
echo "실패: 90초 안에 /health 200 안 됨. 마지막 로그:" >&2
docker logs --tail 50 "$NAME" >&2 || true
rm -f "$NEW_FILE"
if [ -z "$PREV_IMAGE" ]; then
  echo "이전 컨테이너 없음(첫 배포): 롤백하지 않고 실패로 끝냄. 서버 확인 필요" >&2
  exit 1
fi
if start "$PREV_IMAGE" "$ENV_FILE" "$PREV_DEPLOYED_AT" && healthy; then
  echo "롤백 성공: $NAME ← $PREV_IMAGE" >&2
else
  echo "롤백 실패: 서버 확인 필요" >&2
fi
exit 1
