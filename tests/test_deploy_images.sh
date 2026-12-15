#!/usr/bin/env bash
# bash tests/test_deploy_images.sh — 실제 Docker나 AWS를 호출하지 않는다.
set -euo pipefail
source <(sed -n '/^cleanup_dev_images() {$/,/^}$/p' deploy/deploy.sh)
repo=test.invalid/ilro-ai
ref() { printf '%s:dev-%040d' "$repo" "$1"; }
IMAGE=$(ref 6)
ENV_NAME=dev
docker() {
  case "$1 $2" in
    'image ls')
      printf '%s\n' "01 $(ref 1)" "06 $IMAGE" "05 $(ref 5)" "04 $(ref 4)" \
        "03 $(ref 3)" "02 $(ref 2)" "01 $repo:prod-latest" "01 $repo:dev-debug" \
        "01 other.invalid/ilro-ai:dev-0000000000000000000000000000000000000000"
      ;;
    'ps -aq')
      if [[ ${FAIL_PS:-} == yes ]]; then return 1; fi
      [[ $3 == --filter ]] || exit 2
      if [[ $4 == "ancestor=$(ref 5)" || $4 == "ancestor=$(ref 2)" ]]; then echo in-use; fi
      ;;
    'image rm')
      [[ $3 == --no-prune && $# == 4 ]] || exit 3
      echo "$4" >&2
      ;;
    *) exit 4 ;;
  esac
}

removed=$(cleanup_dev_images 2>&1 >/dev/null)
[[ $removed == "$(ref 3)"$'\n'"$(ref 1)" ]]
[[ -z $(ENV_NAME=prod cleanup_dev_images 2>&1) ]]
if FAIL_PS=yes cleanup_dev_images; then exit 5; fi
echo 'PASS: only obsolete unused Dev tags removed'
