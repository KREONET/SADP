#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
failed=()

missing_tool() {
  local reason=$1 install=$2 skip=$3
  if [[ ${SADP_REQUIRE_PORTAL_CHECKS:-} == 1 ]]; then
    printf '[FAIL] %s\n' "${reason}" >&2
    printf '[NEXT] %s\n' "${install}" >&2
    failed+=("${reason}")
  else
    printf '[SKIP] %s\n' "${skip}"
  fi
}

# 독립적인 검사는 앞선 실패와 함께 보고해야 한 번에 고칠 수 있다.
run_step() {
  local dir=apps/portal-lite/$1
  shift
  if (cd "${dir}" && "$@"); then
    return 0
  fi
  failed+=("$*")
  printf '[FAIL] portal %s\n' "$*" >&2
  printf '[NEXT] cd %s && %s\n' "${dir}" "$*" >&2
  return 1
}

if command -v go >/dev/null 2>&1; then
  run_step backend go vet ./... || :
  run_step backend go test -count=1 ./... || :
else
  go_version=$(awk '$1 == "go" { print $2; exit }' apps/portal-lite/backend/go.mod)
  missing_tool 'go가 필요함' "Go ${go_version} 설치" 'go 없음: Portal Go 검사 생략'
fi

ui=apps/portal-lite/ui
if ! command -v npm >/dev/null 2>&1; then
  missing_tool 'npm이 필요함' 'Node.js 24와 npm 설치' 'npm 없음: Portal UI 검사 생략'
# 깨끗한 checkout과 lockfile 갱신 때만 재설치해 로컬 반복 검사를 빠르게 유지한다.
elif [[ -d ${ui}/node_modules && -f ${ui}/node_modules/.package-lock.json &&
        ! ${ui}/package-lock.json -nt ${ui}/node_modules/.package-lock.json ]] ||
     run_step ui npm ci --no-audit --no-fund; then
  for check in typecheck lint test; do
    run_step ui npm run "${check}" || :
  done
fi

if ((${#failed[@]})); then
  printf '[FAIL] Portal 검사 실패: %s\n' "${failed[*]}" >&2
  printf '[NEXT] 위 단계를 수정한 뒤 다시 실행: bash ./sadp --test-portal\n' >&2
  exit 1
fi
