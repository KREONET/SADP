#!/usr/bin/env bash
# site.env 하나를 검증한 뒤 현재 노드 역할과 선택 기능에 맞는 기존 설치기를 순서대로 호출한다.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "${ROOT}"

ENV_FILE=/etc/sadp/site.env
PHASE=all
APPLY=false
RESUME=false
ALLOW_DIRTY=false
NODE_NAME=
INTERACTIVE=false
SKIP_IDP_VERIFY=false
WIZARD_OPTIONS=()

usage() {
  cat <<'EOF'
SADP 통합 설치기

사용법:
  sudo bash ./sadp --install --env-file /etc/sadp/site.env [--phase <phase>] [--apply]

phase:
  render   site.env 검증과 계약/매니페스트 생성. 실제 클러스터는 변경하지 않음
  node     현재 호스트 이름으로 server/agent를 판별해 노드 설정 적용
  cluster  control-plane에서 GitOps/플랫폼/서비스/앱/검수를 순서대로 실행
  all      env 렌더·GitOps 반영·노드 순차 재시작·TLS 전환·서비스 설치(기본)

옵션:
  --node-name <name>  hostname -s 대신 WORKER_NODES/CONTROL_PLANE_HOSTNAME의 이름 사용
  --allow-dirty       render --apply에서 기존 worktree 변경을 검토했음을 명시
  --apply             실제 적용. all은 유지보수 중단을 포함해 자동 재시작함
  --resume            all에서 입력이 같고 정상인 완료 노드는 재시작을 건너뜀
  --interactive       질문으로 --env-file을 생성한 뒤 같은 phase 실행
  --advanced          --interactive의 기본값 묶음·로컬 탐지 없이 상세 질문
  --no-detect         --interactive의 로컬 NIC·RKE2 클러스터 조회 생략
  --repair            --interactive에서 기존 env를 검증하고 오류 항목만 수정
  --resume-draft      --interactive에서 site.env 기준선이 같은 답변 초안으로 질문을 이어감
  --skip-idp-verify   render/all 전 외부 IdP discovery 대조 생략(폐쇄망 전용, [WARN] 남김)

안전한 기본 동작:
  --apply가 없으면 site.env와 실행 계획만 검사한다. 개별 node/cluster --apply는
  checkout이 site.env와 정확히 일치해야 한다. all은 렌더한 생성물만 commit/push한다.
  --interactive는 --apply 없이도 답변을 검증해 env 파일을 저장한 뒤 계획을 출력한다.
EOF
}

die_next() {
  local message=$1 step
  shift
  printf '[FAIL] %s\n' "${message}" >&2
  for step in "$@"; do printf '[NEXT] %s\n' "${step}" >&2; done
  exit 1
}

usage_error() {
  printf '[FAIL] %s\n[NEXT] %s\n' "$1" "${2:-bash ./sadp --install --help}" >&2
  exit 2
}

while (($#)); do
  case "$1" in
    --env-file|--phase|--node-name)
      [[ -n ${2:-} ]] || usage_error "$1 값 필요"
      ;;
  esac
  case "$1" in
    --env-file) ENV_FILE=$2; shift ;;
    --phase) PHASE=$2; shift ;;
    --node-name) NODE_NAME=$2; shift ;;
    --allow-dirty) ALLOW_DIRTY=true ;;
    --apply) APPLY=true ;;
    --resume) RESUME=true ;;
    --interactive) INTERACTIVE=true ;;
    --advanced|--no-detect|--repair|--resume-draft) WIZARD_OPTIONS+=("$1") ;;
    --skip-idp-verify) SKIP_IDP_VERIFY=true ;;
    -h|--help) usage; exit 0 ;;
    *) usage_error "알 수 없는 인자: $1" ;;
  esac
  shift
done

case "${PHASE}" in
  render|node|cluster|all) ;;
  *) usage_error "--phase는 render|node|cluster|all 중 하나여야 함" ;;
esac
if [[ ${RESUME} == true && ${PHASE} != all ]]; then
  usage_error "--resume은 --phase all과 함께 사용하십시오" "통합 설치를 이어가려면 --phase all --resume으로 실행하라"
fi
if [[ ${INTERACTIVE} == false && ${#WIZARD_OPTIONS[@]} -gt 0 ]]; then
  usage_error "${WIZARD_OPTIONS[*]} 옵션에는 --interactive가 필요함" "같은 명령에 --interactive를 추가하라"
fi
if [[ ${INTERACTIVE} == true ]]; then
  args=(--output "${ENV_FILE}" --phase "${PHASE}")
  args+=("${WIZARD_OPTIONS[@]}")
  [[ ${RESUME} == false ]] || args+=(--resume)
  [[ ${APPLY} == false ]] || args+=(--apply)
  [[ -z ${NODE_NAME} ]] || args+=(--node-name "${NODE_NAME}")
  [[ ${ALLOW_DIRTY} == false ]] || args+=(--allow-dirty)
  [[ ${SKIP_IDP_VERIFY} == false ]] || args+=(--skip-idp-verify)
  exec python3 scripts/install/sadp-install-wizard.py "${args[@]}"
fi
printf -v env_arg '%q' "${ENV_FILE}"
[[ -e ${ENV_FILE} ]] || die_next "site.env 파일이 없음: ${ENV_FILE}" \
  "sudo bash ./sadp --install --interactive --env-file ${env_arg} 로 생성하거나 --env-file로 기존 파일을 지정하라"
[[ -r ${ENV_FILE} ]] || die_next "site.env를 읽을 수 없음: ${ENV_FILE}" "파일 권한을 확인하고 sudo로 같은 명령을 다시 실행하라"

# render는 site.env 값을 계약·Portal values·Squid allowlist까지 퍼뜨린다. 형식 검사만 통과한
# 잘못된 IdP endpoint가 퍼진 뒤 로그인 단계에서야 드러나지 않게, 렌더 전에 실제 discovery와
# 대조한다. node/cluster phase는 이미 렌더된 checkout을 쓰고 worker는 외부망이 없을 수 있어
# 여기서 다시 묻지 않는다. 폐쇄망처럼 IdP에 닿을 수 없는 경우만 명시적으로 생략한다.
if [[ ${PHASE} == render || ${PHASE} == all ]]; then
  if [[ ${SKIP_IDP_VERIFY} == true ]]; then
    printf '[WARN] --skip-idp-verify: 외부 IdP discovery 대조를 생략함. endpoint 오류는 OIDC 단계에서야 드러난다. 가능한 곳에서 bash ./sadp --verify-idp --env-file <site.env>로 먼저 확인하라\n' >&2
  else
    bash scripts/verify/verify-idp-discovery.sh --env-file "${ENV_FILE}" \
      || die_next "외부 IdP discovery 대조 실패로 설치를 중단함" \
        "bash ./sadp --verify-idp --env-file ${env_arg} 로 확인하라. 폐쇄망에서만 --skip-idp-verify로 생략할 수 있다"
  fi
fi
if [[ ${PHASE} == all ]]; then
  args=(--env-file "${ENV_FILE}")
  [[ ${RESUME} == false ]] || args+=(--resume)
  [[ ${APPLY} == false ]] || args+=(--apply)
  [[ -z ${NODE_NAME} ]] || args+=(--node-name "${NODE_NAME}")
  [[ ${ALLOW_DIRTY} == false ]] || args+=(--allow-dirty)
  exec python3 scripts/install/sadp-install-all.py "${args[@]}"
fi
if [[ ${APPLY} == true && $(id -u) -ne 0 && ${PHASE} != render ]]; then
  retry=(sudo bash ./sadp --install --env-file "${ENV_FILE}" --phase "${PHASE}" --apply)
  [[ -z ${NODE_NAME} ]] || retry+=(--node-name "${NODE_NAME}")
  die_next "node/cluster 적용은 root로 실행해야 함" "$(printf '%q ' "${retry[@]}")"
fi

note() { printf '[INFO] %s\n' "$*"; }
ok() { printf '[OK]   %s\n' "$*"; }

print_command() {
  printf '       '
  printf '%q ' "$@"
  printf '\n'
}

step() {
  local label=$1
  shift
  note "${label}"
  print_command "$@"
  if [[ ${APPLY} == true ]]; then
    "$@"
  fi
}

require_input_file() {
  local path=$1 label=$2 owner mode path_arg fix_permissions
  [[ -n ${path} ]] || die_next "${label} 경로가 site.env에 없음" "site.env에 ${label}의 파일 경로를 지정하라"
  [[ -f ${path} && ! -L ${path} ]] || die_next "${label}가 일반 파일이 아님: ${path}" \
    "root 소유의 일반 파일을 준비하고 site.env에 그 경로를 지정하라"
  printf -v path_arg '%q' "${path}"
  fix_permissions="sudo chown root:root -- ${path_arg} && sudo chmod 0600 -- ${path_arg}"
  owner=$(stat -c '%u' -- "${path}")
  mode=$(stat -c '%a' -- "${path}")
  [[ ${owner} == 0 ]] || die_next "${label} 소유자는 root여야 함: ${path}" "${fix_permissions}"
  [[ ${mode} == 400 || ${mode} == 600 ]] \
    || die_next "${label} mode는 0400 또는 0600이어야 함: ${path}" "${fix_permissions}"
  [[ -s ${path} ]] || die_next "${label}가 비어 있음: ${path}" "${label}에 필요한 값을 저장한 뒤 같은 명령을 다시 실행하라"
}

configure=(python3 scripts/site/configure-site.py --env-file "${ENV_FILE}")
if [[ ${PHASE} == render ]]; then
  configure+=(--check)
else
  configure+=(--check-rendered)
fi
"${configure[@]}"

# configure-site의 엄격한 parser/validator를 통과한 값만 source한다. 원본 site.env를
# source하지 않으므로 command substitution이나 Secret처럼 보이는 key가 shell에 들어오지 않는다.
install_env=$(python3 scripts/site/configure-site.py --env-file "${ENV_FILE}" --print-install-env) \
  || die_next "설치 입력 추출 실패" "python3 scripts/site/configure-site.py --env-file ${env_arg} --check"
eval "${install_env}"
note "외부 OIDC issuer 연결: ${OIDC_ISSUER} (IdP 설정은 설치기 관리 대상 아님)"

if [[ ${APPLY} == true ]]; then
  case "${BASE_DOMAIN}" in
    *.example.invalid|example.invalid) die_next "예제 BASE_DOMAIN을 실제 설치에 사용할 수 없음" "site.env의 BASE_DOMAIN을 사이트 도메인으로 변경하라" ;;
  esac
  [[ ${FORGEJO_REPO_URL} != *example.invalid* ]] \
    || die_next "예제 Forgejo URL을 실제 설치에 사용할 수 없음" "site.env의 FORGEJO_REPO_URL을 사이트 저장소 주소로 변경하라"
  [[ ${OCI_REGISTRY} != *example.invalid* ]] \
    || die_next "예제 Registry URL을 실제 설치에 사용할 수 없음" "site.env의 OCI_REGISTRY를 사이트 레지스트리 주소로 변경하라"
  case "${PUBLIC_IP}" in
    192.0.2.*|198.51.100.*|203.0.113.*) die_next "문서 전용 PUBLIC_IP를 실제 설치에 사용할 수 없음" "site.env의 PUBLIC_IP를 사이트 공인 주소로 변경하라" ;;
  esac
fi

if [[ ${PHASE} == render ]]; then
  if [[ ${APPLY} == true ]]; then
    if ! command -v helm >/dev/null 2>&1; then
      helm_version=$(python3 -c 'import yaml; print(yaml.safe_load(open("versions.lock.yaml"))["delivery"]["helm"])' 2>/dev/null) || helm_version=
      die_next "helm이 필요함(렌더 회귀 검사)" "helm${helm_version:+ ${helm_version}} 설치 후 재실행하라(versions.lock.yaml delivery.helm)" \
        "설치 절차: docs/installation.md"
    fi
    write=(python3 scripts/site/configure-site.py --env-file "${ENV_FILE}" --write)
    [[ ${ALLOW_DIRTY} == false ]] || write+=(--allow-dirty)
    step "site.env에서 계약과 전체 생성물 렌더" "${write[@]}"
    note "생성 diff를 검토해 사이트 전용 branch에 commit/push한 뒤 node/cluster phase를 실행한다"
  else
    note "검사만 완료. 생성하려면 --phase render --apply"
  fi
  exit 0
fi

if [[ -z ${NODE_NAME} ]]; then
  NODE_NAME=$(hostname -s)
fi

NODE_ROLE=
NODE_IP=
if [[ ${NODE_NAME} == "${CONTROL_PLANE_HOSTNAME}" ]]; then
  NODE_ROLE=server
  NODE_IP=${CONTROL_PLANE_IP}
else
  IFS=, read -ra worker_entries <<<"${WORKER_NODES}"
  for entry in "${worker_entries[@]}"; do
    worker_name=${entry%%=*}
    worker_ip=${entry#*=}
    if [[ ${NODE_NAME} == "${worker_name}" ]]; then
      NODE_ROLE=agent
      NODE_IP=${worker_ip}
      break
    fi
  done
fi

if [[ ${PHASE} == node || ${PHASE} == all ]]; then
  [[ -n ${NODE_ROLE} ]] \
    || die_next "현재 노드 '${NODE_NAME}'가 CONTROL_PLANE_HOSTNAME/WORKER_NODES에 없음" \
      "hostname -s를 site.env의 CONTROL_PLANE_HOSTNAME/WORKER_NODES와 비교하거나 --node-name <name>으로 지정하라"
  note "현재 노드: ${NODE_NAME} role=${NODE_ROLE} internal-ip=${NODE_IP}"

  internal_only=false
  [[ ${NODE_ROLE} != agent || ${WORKER_INTERNAL_ONLY:-false} != true ]] || internal_only=true
  nic_check=(python3 scripts/lib/node-interface-preflight.py
    --internal-interface "${INTERNAL_INTERFACE}" --external-interface "${EXTERNAL_INTERFACE}"
    --internal-ip "${NODE_IP}" --guarded-interfaces "${GUARDED_INTERFACES}")
  [[ ${internal_only} != true ]] || nic_check+=(--internal-only)
  step "노드 설정 변경 전 NIC 확인" "${nic_check[@]}"
  # Pod가 한 노드에 몰려도 sidecar가 too many open files로 죽지 않게 inotify 하한을 먼저 둔다.
  node_sysctl=(bash scripts/node/install-node-sysctl.sh)
  [[ ${APPLY} != true ]] || node_sysctl+=(--apply)
  step "노드 inotify 한도(sysctl, 재시작 없음)" "${node_sysctl[@]}"
  # Envoy Gateway·Portal은 HTTPS_PROXY를 쓰지 않는다. 이 노드에 IdP로 가는 route가 없는데 relay도
  # 꺼져 있으면 설치가 끝난 뒤 SecurityPolicy 미수락으로만 드러난다. 노드 설정 전에 멈춘다.
  # 읽기 전용(route 조회)이라 계획 모드에서도 실행한다.
  note "외부 IdP 경로 확인(relay 꺼짐일 때 이 노드의 route)"
  route_rc=0
  python3 scripts/lib/diagnose.py node-idp-route || route_rc=$?
  # 3은 이름 해석 실패로 판정 불가다. 막지 않고 위 [WARN]만 남긴다.
  ((route_rc == 0 || route_rc == 3)) \
    || die_next "IdP 경로 없음" "위 진단에 따라 relay를 켜거나 이 노드에 IdP route를 만든 뒤 재실행하라"

  # 이후 containerd/Helm/이미지 작업이 모두 계약 프록시를 전제로 한다. Squid 담당 노드에서는
  # 다른 node 설정보다 먼저 프록시를 올려야 원툴 설치 순서가 env 검증 → egress 준비 → 소비자
  # 설정이 된다. Squid 자체 package만 승인된 direct mirror 또는 기존 upstream proxy로 bootstrap한다.
  if [[ ${NODE_IP} == "${SQUID_INTERNAL_IP}" ]]; then
    step "계약 기반 Squid egress 선행 설치" bash scripts/node/install-squid-egress.sh
    # Envoy Gateway는 Squid를 쓰지 않으므로 외부 IdP 경로를 같은 egress 호스트의 SNI relay로 준다.
    if [[ ${IDP_RELAY_ENABLED:-false} == true ]]; then
      relay=(bash scripts/node/install-idp-relay.sh)
      [[ ${APPLY} != true ]] || relay+=(--apply)
      step "Envoy Gateway용 외부 IdP SNI relay" "${relay[@]}"
    fi
  fi

  node_config=(bash scripts/node/install-rke2-node-config.sh --role "${NODE_ROLE}")
  identity=(bash scripts/node/install-rke2-network-identity.sh
    --role "${NODE_ROLE}"
    --internal-ip "${NODE_IP}"
    --internal-interface "${INTERNAL_INTERFACE}"
    --service-cidr "${SERVICE_CIDR}")
  [[ ${internal_only} == true ]] || identity+=(--external-interface "${EXTERNAL_INTERFACE}")
  [[ ${NODE_ROLE} != agent ]] \
    || identity+=(--server-url "https://${RKE2_SERVER_ENDPOINT}:9345")

  guard=(bash scripts/node/install-rke2-interface-guard.sh
    --external-interface "${EXTERNAL_INTERFACE}"
    --blocked-tcp-ports "${INTERNAL_ALLOWED_TCP_PORTS}")
  IFS=, read -ra guarded_entries <<<"${GUARDED_INTERFACES}"
  for guarded in "${guarded_entries[@]}"; do
    [[ -z ${guarded} ]] || guard+=(--guarded-interface "${guarded}")
  done
  containerd_proxy=(bash scripts/node/install-rke2-containerd-proxy.sh --role "${NODE_ROLE}")
  docker_proxy=(bash scripts/node/install-docker-proxy.sh)

  if [[ ${APPLY} == true ]]; then
    node_config+=(--apply)
    identity+=(--apply)
    guard+=(--apply)
    containerd_proxy+=(--apply)
    docker_proxy+=(--apply)
  fi
  step "RKE2 계약 소유 설정 병합" "${node_config[@]}"
  step "RKE2 내부망 identity 고정" "${identity[@]}"
  if [[ ${internal_only} == true ]]; then
    note "내부망 전용 worker: 외부 NIC identity/default route 검사와 외부/guarded guard 설치 생략"
  else
    step "외부/guarded interface 관리 포트 guard" "${guard[@]}"
  fi
  step "RKE2 embedded containerd proxy" "${containerd_proxy[@]}"
  if [[ ${NODE_ROLE} == server ]]; then
    step "monitoring image pull용 Docker daemon proxy" "${docker_proxy[@]}"
  fi

  upstream_address=${CLUSTER_UPSTREAM_DNS%:*}
  if [[ -n ${CLUSTER_UPSTREAM_DNS} && ${NODE_IP} == "${upstream_address}" ]]; then
    step "CoreDNS용 내부 DNS forwarder" bash scripts/node/install-dns-forwarder.sh
  fi

  if [[ ${APPLY} == true ]]; then
    note "RKE2는 자동 재시작하지 않았다. 노드를 drain한 유지보수 창에서 systemctl restart rke2-${NODE_ROLE} 실행 후 Ready를 확인한다"
    if [[ ${NODE_ROLE} == server ]]; then
      note "Docker도 자동 재시작하지 않았다. cluster phase 전에 systemctl restart docker 후 --install-docker-proxy --check를 실행한다"
    fi
  fi
fi

if [[ ${PHASE} == node ]]; then
  exit 0
fi

[[ ${NODE_NAME} == "${CONTROL_PLANE_HOSTNAME}" ]] \
  || die_next "cluster phase는 control-plane '${CONTROL_PLANE_HOSTNAME}'에서만 실행 가능" "control-plane 호스트에서 같은 명령을 실행하라"

KUBECTL_BIN=${KUBECTL_BIN:-/var/lib/rancher/rke2/bin/kubectl}
KUBECONFIG_PATH=${KUBECONFIG_PATH:-/etc/rancher/rke2/rke2.yaml}
kctl() { "${KUBECTL_BIN}" --kubeconfig "${KUBECONFIG_PATH}" "$@"; }
# OnDelete revision 보고 함수만 쓴다. 이 파일은 함수 정의만 있어 source해도 부작용이 없다.
source scripts/lib/openbao-oidc.sh

apply_dns_secret() {
  kctl create namespace cert-manager --dry-run=client -o yaml | kctl apply -f - >/dev/null
  kctl create secret generic "${DNS_CREDENTIAL_SECRET_NAME}" -n cert-manager \
    --from-file="${DNS_CREDENTIAL_SECRET_KEY}=${SADP_DNS_TSIG_SECRET_FILE}" \
    --dry-run=client -o yaml | kctl apply -f - >/dev/null
  ok "RFC2136 TSIG Secret을 root 전용 파일에서 적용(값은 출력하지 않음)"
}

wait_for_argo_applications() {
  local deadline missing application
  mapfile -t expected < <(python3 - <<'PY'
import glob
import yaml

for path in sorted(glob.glob("argocd/applications/*.yaml")):
    for document in yaml.safe_load_all(open(path, encoding="utf-8")):
        if isinstance(document, dict) and document.get("kind") == "Application":
            print(document["metadata"]["name"])
PY
  )
  deadline=$((SECONDS + 600))
  while ((SECONDS < deadline)); do
    missing=()
    for application in "${expected[@]}"; do
      kctl get applications.argoproj.io -n devtroncd "${application}" >/dev/null 2>&1 \
        || missing+=("${application}")
    done
    ((${#missing[@]})) || { ok "Argo app-of-apps Application 생성 확인"; return 0; }
    sleep 5
  done
  die_next "Argo Application 생성 timeout: ${missing[*]}" \
    "kubectl -n devtroncd get applications" \
    "kubectl -n devtroncd describe application platform-bootstrap" \
    "sudo bash ./sadp --configure-argocd-repo --check"
}

wait_for_install_revision() {
  local application deadline revision status
  [[ ${SADP_INSTALL_ALL:-false} == true ]] || return 0
  [[ ${SADP_INSTALL_REVISION:-} =~ ^[0-9a-f]{40}$ ]] || die_next "통합 설치 Git revision 없음" \
    "통합 설치 진입점에서 --phase all 계획과 Git revision을 확인한 뒤 적용하라"
  for application in platform-bootstrap platform-resources; do
    kctl annotate applications.argoproj.io -n devtroncd "${application}" \
      argocd.argoproj.io/refresh=hard --overwrite >/dev/null
    deadline=$((SECONDS + 900))
    while ((SECONDS < deadline)); do
      revision=$(kctl get applications.argoproj.io -n devtroncd "${application}" \
        --request-timeout=15s -o jsonpath='{.status.sync.revision}' 2>/dev/null || true)
      status=$(kctl get applications.argoproj.io -n devtroncd "${application}" \
        --request-timeout=15s -o jsonpath='{.status.sync.status}' 2>/dev/null || true)
      [[ ${revision} != "${SADP_INSTALL_REVISION}" || ${status} != Synced ]] || break
      sleep 5
    done
    [[ ${revision} == "${SADP_INSTALL_REVISION}" && ${status} == Synced ]] \
      || die_next "${application}이 이번 설치 revision으로 동기화되지 않음" \
        "kubectl -n devtroncd get application ${application} -o jsonpath='{.status.sync}'" \
        "sudo bash ./sadp --configure-argocd-repo --check 로 저장소 연결을 확인한 뒤 다시 실행하라"
  done
}

# Devtron Helm repository와 뒤의 외부 image pull을 시작하기 전에 실제 허용/차단 요청으로 Squid를
# 확인한다. proxy.env 파일 존재만 검사하면 daemon 미기동이나 잘못된 allowlist를 늦게 발견한다.
step "패키지·차트 설치 전 Squid egress 확인" bash scripts/verify/verify-squid-egress.sh

step "StorageClass 부재 시 local-path 준비" \
  bash scripts/cluster/install-local-path-storage.sh --apply

step "기존 RKE2 클러스터 선행 조건 검사" bash scripts/cluster/preflight.sh

step "monitoring image pull용 Docker daemon Squid 확인" \
  bash scripts/node/install-docker-proxy.sh --check

# Prometheus/Loki/Alloy Application이 생긴 뒤 이미지를 넣으면 폐쇄망 worker에서 먼저
# ImagePullBackOff가 난다. 원툴 경로는 Argo bootstrap 전에 승인 목록을 Squid 경유로 받아
# 모든 노드 containerd에 넣고, 뒤 platform 단계에는 중복 동기화를 건너뛰라고 알린다.
monitoring_images=${ROOT}/platform/monitoring/images.txt
state_root=${SADP_STATE_DIR:-/var/lib/sadp}
if [[ -s ${state_root}/monitoring-images.txt ]]; then
  monitoring_images=${state_root}/monitoring-images.txt
  note "사이트 전용 monitoring 이미지 목록 사용: ${monitoring_images}"
fi
monitoring_images_preloaded=false
if [[ ${SADP_INSTALL_MONITORING} != true ]]; then
  note "SADP_INSTALL_MONITORING=false: monitoring image 선배포를 건너뜀"
elif [[ -s ${monitoring_images} ]]; then
  step "Prometheus/Loki/Alloy 이미지 Squid 경유 선배포" \
    bash scripts/cluster/sync-external-images.sh --image-list "${monitoring_images}"
  monitoring_images_preloaded=true
else
  note "monitoring 이미지 목록이 없어 선배포를 건너뜀: ${monitoring_images}"
fi

devtron=(bash scripts/cluster/install-devtron.sh)
[[ ${APPLY} != true ]] || devtron+=(--apply)
step "Devtron과 번들 Argo CD 자동 준비" "${devtron[@]}"

if [[ ${TLS_SOURCE} == acme ]]; then
  if [[ ${APPLY} == true ]]; then
    require_input_file "${SADP_DNS_TSIG_SECRET_FILE}" "RFC2136 TSIG 파일"
    note "RFC2136 TSIG Secret 적용"
    apply_dns_secret
  else
    note "RFC2136 TSIG Secret 적용"
    print_command kubectl -n cert-manager create secret generic "${DNS_CREDENTIAL_SECRET_NAME}" \
      --from-file="${DNS_CREDENTIAL_SECRET_KEY}=${SADP_DNS_TSIG_SECRET_FILE}"
  fi
fi

if [[ ${SADP_INSTALL_GITOPS} == true ]]; then
  if [[ ${APPLY} == true ]]; then
    require_input_file "${SADP_ARGO_REPO_TOKEN_FILE}" "Argo 저장소 token 파일"
  fi
  step "Argo CD Git/Helm repository 연결" \
    bash scripts/cluster/configure-argocd-repo.sh \
      --token-file "${SADP_ARGO_REPO_TOKEN_FILE}" \
      --username "${SADP_ARGO_REPO_USERNAME}"
  step "Argo AppProject 적용" \
    "${KUBECTL_BIN}" --kubeconfig "${KUBECONFIG_PATH}" apply -f argocd/appproject.yaml
  step "Argo app-of-apps bootstrap 적용" \
    "${KUBECTL_BIN}" --kubeconfig "${KUBECONFIG_PATH}" apply -f argocd/bootstrap-application.yaml
  if [[ ${APPLY} == true ]]; then
    wait_for_argo_applications
  else
    note "적용 모드에서는 최대 10분 동안 모든 argocd/applications Application 생성을 기다림"
  fi
else
  note "SADP_INSTALL_GITOPS=false: 기존 Argo GitOps 연결을 사용"
fi

platform_install=(bash scripts/cluster/install-testbed-platform.sh)
[[ ${monitoring_images_preloaded} != true ]] \
  || platform_install+=(--skip-monitoring-image-sync)
step "SADP 플랫폼 기반 서비스 설치" "${platform_install[@]}"
if [[ ${APPLY} == true ]]; then
  wait_for_install_revision
fi

# OpenBao StatefulSet은 OnDelete라 platform 단계가 템플릿을 바꿔도 기존 Pod는 교체되지 않는다.
# cluster phase가 끝날 때마다 revision 뒤처짐을 [WARN]으로 남겨 다음 OIDC 단계의 exec 실패를
# 미리 알린다. Pod는 건드리지 않는다(교체는 unseal을 동반하는 유지보수 결정이다).
report_openbao_revision_lag() {
  if [[ ${APPLY} == true ]]; then
    openbao_report_ondelete_revision_lag openbao
  else
    note "적용 모드에서는 마지막에 openbao OnDelete StatefulSet의 Pod revision 뒤처짐을 [WARN]으로 보고"
  fi
}

if [[ ${EXISTING_GATEWAY_TLS_READY} != true ]]; then
  report_openbao_revision_lag
  note "TLS 인증서 준비 단계이므로 서비스 초기화·앱 배포·검수를 보류한다"
  note "인증서 Ready 확인 후 site.env의 TLS 진행값을 갱신하고 render→commit/push→cluster를 다시 실행한다"
  exit 0
fi

if [[ -n ${SADP_PREBUILT_BUNDLE:-} ]]; then
  step "사전 빌드 bundle 검증과 전체 노드 import" \
    bash scripts/cluster/import-prebuilt-images.sh --bundle "${SADP_PREBUILT_BUNDLE}" --apply
elif [[ ${SADP_BUILD_IMAGES} == true ]]; then
  build=(bash scripts/cluster/build-local-images.sh)
  [[ -z ${SADP_BUILD_NODE} ]] || build+=(--build-node "${SADP_BUILD_NODE}")
  step "SADP 로컬 이미지 빌드와 전체 노드 import" "${build[@]}"
fi

if [[ ${SADP_INSTALL_ALL:-false} == true ]]; then
  # 단일 명령 설치가 복구 재료 사용까지 명시적으로 수행한다. 개별 cluster 경계는 유지한다.
  step "OpenBao 초기화와 root-only 복구 재료 준비" \
    bash scripts/cluster/bootstrap-testbed-services.sh --init-only
  step "OpenBao 명시적 unseal 및 active Ready" bash scripts/ops/unseal-openbao.sh --apply
fi

step "OpenBao 서비스 초기화(OIDC config 제외)" \
  bash scripts/cluster/bootstrap-testbed-services.sh --skip-openbao-oidc

# 외부 IdP client는 관리자가 미리 만들고 Secret 파일을 배치한다. Certificate/Gateway/discovery 중
# 하나라도 실패하면 OpenBao OIDC config API는 호출하지 않는다.
step "Gateway/TLS/OIDC discovery preflight 후 OpenBao OIDC 설정" \
  bash scripts/ops/configure-openbao-oidc.sh --apply

if [[ ${SADP_DEPLOY_APPS} == true ]]; then
  if [[ ${APPLY} == true ]]; then
    require_input_file "${SADP_REGISTRY_PULL_DOCKERCONFIG}" "Registry pull Docker config"
    require_input_file "${SADP_REGISTRY_PUSH_DOCKERCONFIG}" "Registry push Docker config"
  fi
  # 이 단계를 all에서만 돌리면 개별 cluster phase가 token 없이 앱을 배포해 Portal이 503으로만
  # 보인다(실제 사이트 장애). token 파일이 지정돼 있으면 cluster phase도 같은 값을 다시 넣는다.
  if [[ ${SADP_INSTALL_ALL:-false} == true || -n ${SADP_PORTAL_FORGEJO_TOKEN_FILE:-} ]]; then
    [[ ${APPLY} != true ]] || require_input_file \
      "${SADP_PORTAL_FORGEJO_TOKEN_FILE:?통합 설치 Portal token 파일 필요}" "Portal Forgejo token 파일"
    step "Portal Forgejo 봇 자격증명을 OpenBao에 공급" \
      bash scripts/cluster/install-portal-backend.sh --token-only \
        --forgejo-token-file "${SADP_PORTAL_FORGEJO_TOKEN_FILE:?통합 설치 Portal token 파일 필요}"
  else
    note "SADP_PORTAL_FORGEJO_TOKEN_FILE 미지정: Forgejo 봇 token이 OpenBao에 이미 있어야 한다(없으면 Portal 503)"
  fi
  step "기본 앱과 Portal 배포" bash scripts/cluster/deploy-testbed-apps.sh \
    --registry-pull-dockerconfig "${SADP_REGISTRY_PULL_DOCKERCONFIG}" \
    --registry-push-dockerconfig "${SADP_REGISTRY_PUSH_DOCKERCONFIG}"
fi

if [[ ${SADP_RUN_VERIFY} == true ]]; then
  step "Portal 인증 acceptance" bash scripts/verify/verify-portal-auth.sh
  step "SADP 핵심 acceptance" bash scripts/verify/verify-testbed.sh
fi

report_openbao_revision_lag
ok "SADP 통합 설치 phase=${PHASE} 완료"
