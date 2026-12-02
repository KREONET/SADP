# SADP 설치 가이드

실행 중인 RKE2 클러스터에 SADP를 설치하는 관리자를 위한 안내입니다.
설치를 마치면 기본 앱과 Portal에 접속하고, 조직 로그인과 Secret 공급이 동작하는지 확인합니다.
운영체제와 RKE2 신규 설치는 먼저 별도로 준비해야 합니다.

## 이 문서를 따라가는 방법

1. [필요한 도구](#먼저-설치할-도구--docker-nodejs-helm)와 [선행 조건](#1-선행-조건-확인)을 확인합니다.
2. [입력 방식](#설치-입력-방식-선택)을 골라 사이트 설정과 관리자 전용 Secret 파일을 준비합니다.
3. [통합 설치](#한-명령으로-설치) 또는 [단계별 설치](#처음-설치-10단계) 중 하나를 선택합니다.
4. [설치 검수](#10-acceptance와-인수인계)가 통과하면 운영 담당자에게 결과를 넘깁니다.

**통합 설치**는 준비된 입력으로 전체 과정을 자동으로 진행하며 노드 재시작과 Git 쓰기를 포함합니다.
**단계별 설치**는 아래 본문 1~10절을 따라가며 설정 검토와 재시작을 직접 진행합니다.
두 절차를 한꺼번에 실행하지 마세요. 단일 서버(single)는 worker 작업을 건너뜁니다.
제공받은 인증서(`TLS_SOURCE=provided`)를 사용하는 사이트는 ACME의 staging/production 발급을 진행하지 않습니다.

설정 이름이 낯설면 [기본 개념](concepts.md)을 먼저 읽으세요.
`<PLACEHOLDER>`는 실제 값으로 바꿀 자리이며, `dotenv` 블록은 터미널 명령이 아니라 파일에 넣을 내용입니다.

### 실행 위치 확인

| 위치 | 실행할 작업 |
| --- | --- |
| 관리 워크스테이션 또는 control-plane의 저장소 | 설정 생성, diff 검토, `bash ./sadp --test`, Git 기록 |
| control-plane(클러스터 관리 서버) | 통합 `all`, `cluster` 단계, 설치 검수, OpenBao 초기화·잠금 해제 |
| 각 노드 자신 | `node` 단계, 자기 RKE2 서비스의 설정·재시작·검사 |
| Squid 담당 노드 | 프록시 적용과 외부 통신 검사. 다른 노드보다 먼저 준비 |

이후 명령은 별도 표시가 없으면 해당 서버의 **SADP 저장소 루트**에서 실행합니다.
짧게 쓴 `kubectl` 명령은 control-plane에서 RKE2 도구와 kubeconfig가 설정된 셸을 기준으로 합니다.
해당 절의 관리자 권한이 있는 셸에서 필요하면 다음을 설정하세요.

```bash
export PATH="/var/lib/rancher/rke2/bin:${PATH}"
export KUBECONFIG=/etc/rancher/rke2/rke2.yaml
```

kubeconfig는 클러스터 관리자 접속 정보입니다. 읽기 권한을 넓히거나 일반 사용자에게 전달하지 마세요.

## 먼저 설치할 도구 — Docker, Node.js, Helm

SADP 설치기는 아래 세 도구를 **설치하지 않고 있는지만 확인합니다.** 처음 설치 10단계를 시작하기
전에 먼저 설치합니다.

| 도구 | 필요한 곳 | 쓰는 단계 | 없으면 |
| --- | --- | --- | --- |
| Docker Engine (`docker.service` 실행 중) | control-plane | 통합 설치기 사전 검사, 모니터링 이미지 동기화 | 설치 중단 |
| Helm (`versions.lock.yaml`의 `delivery.helm`, 현재 3.21.3) | control-plane, 관리 워크스테이션 | `bash ./sadp --test`의 `render-test.sh`, cluster phase | `--test`가 `[FAIL]` |
| Node.js 22.15+ 또는 24+ (`apps/portal-lite/ui/package.json`의 `engines`) | 관리 워크스테이션 | `--test`의 Portal UI 래퍼 시험, UI `npm run dev/build` | 래퍼 시험이 `[SKIP]` |

Docker 설치 명령과 상태 확인은 [한 명령으로 설치](#한-명령으로-설치)의 Docker 절을 따릅니다.
Helm은 고정 버전 바이너리를 공식 checksum으로 확인한 뒤 PATH에 둡니다.
아래 예시는 Linux `amd64`용이며, Python의 PyYAML 모듈이 먼저 필요합니다.
다른 CPU 아키텍처에서는 맞는 배포 파일을 사용하세요. checksum은 내려받은 파일의 손상 여부를 확인합니다.

```bash
version=$(python3 -c 'import yaml; print(yaml.safe_load(open("versions.lock.yaml"))["delivery"]["helm"])')
archive="helm-v${version}-linux-amd64.tar.gz"
curl -fsSLO "https://get.helm.sh/${archive}"
curl -fsSLO "https://get.helm.sh/${archive}.sha256sum"
sha256sum -c "${archive}.sha256sum"
tar -xzf "${archive}" linux-amd64/helm
sudo install -m 0755 linux-amd64/helm /usr/local/bin/helm
```

Node.js를 nvm으로 설치했다면 `sudo`의 `secure_path`에서 `node`가 보이지 않습니다. `--test`는
일반 사용자로 실행하거나 PATH에 `node`를 둔 채 실행합니다. Portal 이미지 빌드는 이미지 안의
Node.js를 쓰므로 노드에 Node.js를 설치할 필요는 없습니다.

```bash
docker version --format '{{.Server.Version}}'   # control-plane
helm version --short
node --version
```

## 처음 설치 10단계

아래 표는 **단계별 설치의 길잡이**입니다. 각 행의 할 일을 링크된 본문에서 수행한 뒤 성공 조건을
확인하세요. 성공 확인 명령만 실행해서는 설치되지 않습니다.
어디서 막혔는지 모르겠으면 control-plane에서 다음 진단을 실행합니다.
처음 막힌 단계와 다음 명령을 안내하며 클러스터를 바꾸지 않습니다.

```bash
sudo bash ./sadp --doctor --env-file /etc/sadp/site.env
```

| # | 할 일 | 성공 확인 | 실패하면 |
| --- | --- | --- | --- |
| 1 | RKE2 노드와 도구 확인 | `sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml get nodes` 모두 `Ready`, 각 노드 `sudo bash ./sadp --install-node-sysctl --check` | [1. 선행 조건](#1-선행-조건-확인) |
| 2 | `/etc/sadp/site.env` 작성 | `python3 scripts/site/configure-site.py --env-file /etc/sadp/site.env --check`가 `[OK]` | [2. site.env](#2-siteenv와-root-전용-secret-파일-준비), [사이트 설정](site-configuration.md) |
| 3 | 외부 IdP 값 대조 | `bash ./sadp --verify-idp --env-file /etc/sadp/site.env`가 `[OK]` | [외부 인증 연결](site-configuration.md#외부-인증-연결) |
| 4 | 설정 생성·시험·commit/push, node bundle 배포 | `bash ./sadp --test` 종료 코드 0, 노드별 bundle checksum 일치 | [3. render](#3-render-계획--생성--테스트--commitpush), [4. node bundle](#4-secret-없는-node-bundle을-모든-노드에-배포) |
| 5 | Squid 노드 적용(Squid, 필요 시 IdP relay) | `sudo bash ./sadp --install-squid --check` (relay를 켰으면 `--install-idp-relay --check`) | [5. Squid 노드](#5-squid-담당-노드부터-node-phase-적용), [IdP relay](network-egress.md#외부-idp-sni-relay) |
| 6 | 나머지 노드 적용·재시작 | 1단계 명령에서 모든 노드 `Ready` | [6. 노드 재시작](#6-나머지-노드-적용과-수동-재시작) |
| 7 | cluster phase | `sudo bash ./sadp --doctor --env-file /etc/sadp/site.env`가 5단계(OpenBao)까지 `[OK]` | [7. cluster phase](#7-control-plane-cluster-phase) |
| 8 | staging → production TLS | `sudo bash ./sadp --verify-d5` | [8. TLS](#8-staging--production-tls-진행값-반영), [상태 기록 값](site-configuration.md#상태-기록-값은-설정이-아니다) |
| 9 | 서비스 초기화·앱 배포 | `sudo bash ./sadp --doctor --env-file /etc/sadp/site.env`가 `모든 단계 정상` | [9. 서비스·앱](#9-서비스-초기화앱-배포), [설치가 멈췄을 때](#설치가-멈췄을-때) |
| 10 | 설치 결과 검수(acceptance) | `sudo bash ./sadp --verify-testbed` 종료 코드 0 | 각 `[FAIL]` 아래 `[NEXT]` 줄 |

`verify-testbed`와 각 preflight는 `[FAIL]`마다 `[CAUSE]`(분류된 원인)와 `[NEXT]`(다음 명령)를
붙입니다. 이 출력에는 Secret 값, 로그 원문, URL, IP가 들어가지 않으므로 그대로 공유해도 됩니다.

## 전체 흐름

개별 phase 실행 기준입니다. 노드 설정 뒤 재시작과 Ready 확인을 마친 후 클러스터 단계로 넘어갑니다.

```mermaid
flowchart TD
    Ready["1–3. 노드·입력·인증 준비"] --> Render["4. 설정 생성·시험·Git 반영<br/>node bundle 배포"]
    Render --> Nodes["5. Squid 노드 먼저 적용"]
    Nodes --> Restart["6. 노드별 수동 재시작<br/>Ready 확인"]
    Restart --> Cluster["7. cluster phase<br/>GitOps 준비"]
    Cluster --> TLS["8–9. TLS 전환<br/>서비스·앱 배포"]
    TLS --> Verify["10. acceptance<br/>인수인계"]
```

Squid 노드 적용 후 egress를 검증합니다. cluster phase에서는 Squid 재검증, 모니터링 이미지
선배포, Devtron/번들 Argo CD 보장과 GitOps bootstrap을 수행합니다. ACME 인증서는 staging →
production 순으로 발급을 확인한 뒤 HTTPS로 전환합니다.

위 흐름은 개별 phase로 실행할 때의 절차입니다. 기본 `all --apply`는 같은 순서를 자동으로
이어갑니다. `--apply`가 없으면 env 검증과 계획 출력만 하며 접속·재시작·Git 쓰기는 하지 않습니다.

### 한 명령으로 설치

**실행 위치: control-plane.** 기존 RKE2가 Ready이고 아래 입력·권한을 모두 준비한 상태에서 실행합니다.
먼저 계획으로 대상 노드와 선택 단계를 확인하세요.

```bash
sudo bash ./sadp --install --env-file /etc/sadp/site.env --phase all
```

계획이 맞고 서비스 중단이 가능한 시간에 실제 설치를 실행합니다.

```bash
sudo bash ./sadp --install --env-file /etc/sadp/site.env --apply
```

env 파일을 질문·답변으로 만들면서 설치하려면 같은 명령에 `--interactive`를 붙입니다.

```bash
sudo bash ./sadp --install --interactive --apply
```

`--phase all`이 기본입니다. 다음 입력과 권한을 먼저 준비합니다.

- Git 밖의 `site.env`: root 소유 `0600`, 쓰기 가능한 디렉터리. 실제 사이트 값이어야 합니다.
- 깨끗한 checkout과 `FORGEJO_REVISION`과 같은 현재 branch. 실행하는 root 계정에서
  `FORGEJO_REPO_URL`의 해당 branch로 fast-forward push가 가능해야 합니다. 보호 branch라면
  설치용 branch를 사용합니다. 자동 branch 전환·force push·기존 변경의 자동 commit은 하지 않습니다.
- `SADP_GIT_PUSH_TOKEN_FILE`: 선택적인 root 전용 Git 쓰기 token 파일. 비우면 root의 기존
  Git credential helper를 사용합니다. 파일을 지정하면 `SADP_ARGO_REPO_USERNAME` 계정으로
  인증합니다. token은 URL이나 명령행 인자로 넘기지 않습니다.
- 멀티 노드는 control-plane의 root 계정에서 각 worker 내부 IP로 SSH 접속 가능해야 합니다.
  `SADP_SSH_USER`는 기본 `root`이며 다른 계정은 비밀번호 없는 sudo가 필요합니다.
  SSH key와 검증된 known_hosts를 준비합니다. 미확인 host key는 자동 수락하지 않습니다.
  worker에는 Python 3/PyYAML·tar와 실행 중인 RKE2 agent가 필요합니다.
- 외부 IdP에서 발급한 OIDC client Secret 3개(`secure-demo`, `portal`, `openbao`),
  DNS TSIG(ACME 사용 시), Argo 읽기 token,
  registry pull/push 파일을 준비합니다. 앱 배포를 켜면 `SADP_PORTAL_FORGEJO_TOKEN_FILE`도
  지정합니다. Portal 봇의 저장소/PR 권한을 가진 token이며 Argo 읽기 token과 별개입니다.
- control-plane에 Git, Helm, Python 3/PyYAML, jq, OpenSSL, Docker와 RKE2 도구가 필요합니다.
  제공 인증서를 쓰면 기존 `PROVIDED_CERTIFICATE_PATH`/`PROVIDED_PRIVATE_KEY_PATH` 또는
  Gateway의 기존 TLS Secret을 준비합니다.

control-plane만 외부 NIC가 있고 worker는 내부망에만 연결됐다면 기존 `site.env`에 다음을 지정합니다.

```dotenv
WORKER_INTERNAL_ONLY=true
```

`EXTERNAL_INTERFACE`는 control-plane의 외부 NIC 이름으로 유지합니다. worker에서는 내부 NIC·IP를
검사하고 외부 NIC 설정과 외부/guarded interface guard 설치를 생략합니다. 외부/guarded NIC가
실제로 존재하거나 예상하지 않은 공인 주소·외부 default route가 발견되면 보호를 생략하지 않고 중단합니다.
`all`은 이 검사를 drain·설정 변경 전에 수행합니다. 기존에 설치된 guard 규칙은 자동 삭제하지 않습니다.
기본값 `false`는 모든 노드에 계약의 외부 NIC를 요구하는 기존 동작입니다.

**control-plane에는 실행 중인 Docker Engine 서비스도 필요합니다.** RKE2에 포함된 containerd와
별개이며, 통합 설치기의 사전 검사와 모니터링 이미지 동기화에서 사용합니다. `docker` CLI만
있거나 `docker.service`가 `not-found`인 상태로는 설치를 진행할 수 없습니다.

Ubuntu에서 Docker가 아직 설치되지 않았다면 control-plane에서 먼저 실행합니다.

```bash
sudo apt-get update
sudo apt-get install -y docker.io
sudo systemctl enable --now docker
sudo systemctl show rke2-server docker -p Id -p LoadState -p ActiveState -p SubState
```

두 서비스 모두 `LoadState=loaded`, `ActiveState=active`, `SubState=running`인지 확인한 뒤
통합 설치 명령을 실행합니다. Docker가 이미 설치된 서버에서는 재설치하지 않고 상태만 확인합니다.
`all --apply`는 이후 계약의 Docker 프록시 설정을 적용하고 Docker를 재시작합니다.

Authentik Provider 하나를 세 기본 앱에서 공유하려면 `site.env`에 다음 공개값을 지정합니다.
기존 env에는 이 한 줄만 추가하면 다른 답변을 다시 입력할 필요가 없습니다. 마법사에서는
“Provider 하나를 공유할 Client ID”에 같은 값을 입력하면 Portal 전용 Client ID 질문을 생략합니다.

```dotenv
OIDC_SHARED_CLIENT_ID=<AUTHENTIK_CLIENT_ID>
```

이 값이 있으면 secure-demo·Portal·OpenBao가 같은 Client ID를 사용하며, `PORTAL_OIDC_CLIENT_ID`보다
우선합니다. Secret은 한 번의 숨김 입력과 확인 입력으로
`/var/lib/sadp/credentials/oidc-shared-client-secret`에 저장합니다. 무인 설치는 이 파일 하나를
`root:root 0600`으로 준비합니다. 기존 앱별 Secret 파일을 자동 복사하거나 덮어쓰지 않습니다.
공통 값을 비우면 앱별 Provider 방식으로 돌아갑니다. 사용자 생성 AppGroup 앱은 공유 대상이 아닙니다.

Authentik의 해당 OAuth2/OIDC Provider에는 다음 redirect URI를 등록합니다. 설치 계획은 실제
사이트 hostname을 사용한 목록도 출력합니다. Client type은 `Confidential`을 사용합니다.

| 용도 | Redirect URI |
|---|---|
| secure-demo | `https://<SECURE_DEMO_HOST>/oauth2/callback` |
| Portal | `https://<PORTAL_HOST>/api/auth/callback/oidc` |
| OpenBao 웹 | `https://<OPENBAO_HOST>/ui/vault/auth/oidc/oidc/callback` |
| OpenBao CLI | `http://localhost:8250/oidc/callback` |

아래의 앱별 파일 3개 준비 절차는 **공통 Client ID를 비운 경우**에 해당합니다.

터미널에서 `--phase all --apply`를 실행하면 없는 OIDC client Secret만 숨김 입력과 확인 입력을
받습니다. 기존 파일은 다시 묻거나 덮어쓰지 않습니다. Secret은 사용자 비밀번호나 access token이
아니라 외부 IdP에 등록한 각 앱의 client Secret입니다. IdP 등록·Secret 발급 자체는 자동화하지 않습니다.
빈 입력이나 Ctrl+C로 중단해도 이미 준비된 파일은 남아 다음 실행에서 재사용합니다.

무인 실행 및 개별 `cluster` phase는 다음 파일을 미리 준비하십시오. 각 파일에는 해당 Secret
문자열 하나만 저장하며(JSON/key=value 형식 아님), 소유자는 `root:root`, 권한은 `0600`입니다.
기본 위치는 아래와 같고 `SADP_STATE_DIR`을 지정하면 그 디렉터리의 `credentials/`를 사용합니다.

```text
/var/lib/sadp/credentials/oidc-secure-demo-client-secret
/var/lib/sadp/credentials/oidc-portal-client-secret
/var/lib/sadp/credentials/oidc-openbao-client-secret
```

Secret 본문은 `site.env`, Git 또는 명령행 인자에 넣지 않습니다.

`TLS_SOURCE=provided`에서는 control-plane의 **PEM 절대경로를 그대로 입력**할 수 있습니다.
Certbot으로 발급했다면 복사할 필요 없이 다음처럼 지정합니다.

```dotenv
TLS_SOURCE=provided
PROVIDED_CERTIFICATE_PATH=/etc/letsencrypt/live/<CERTIFICATE_NAME>/fullchain.pem
PROVIDED_PRIVATE_KEY_PATH=/etc/letsencrypt/live/<CERTIFICATE_NAME>/privkey.pem
```

기존 `wildcard/fullchain.pem`, `wildcard/privkey.pem`처럼 저장소 루트 기준 `wildcard/` 아래
상대경로도 지원합니다. `..` 포함 경로, `.pem`이 아닌 확장자, 인증서·개인키의 동일 경로는 거부합니다.
PEM 본문은 env나 Git에 넣지 않습니다. 저장 전에는 경로 형식만 검사하며, cluster 단계에서 실제
파일의 apex·wildcard SAN, 7일 이상의 잔여 유효기간, 키 일치를 검증합니다. Certbot 심볼릭 링크는
따라가되 실제 개인키 파일에 그룹·다른 사용자 권한이 있으면 거부합니다(권장 `0600`).
Certbot 갱신만으로 Kubernetes TLS Secret이 자동 갱신되지는 않습니다.

설치기는 etcd snapshot을 만든 뒤 env 렌더·회귀 검사와 생성물 commit/push를 수행하고,
worker를 한 대씩 drain·설정·재시작합니다. 새 Node lease와 Ready를 확인한 뒤 원래
스케줄 가능했던 노드만 uncordon합니다. control-plane과 Docker도 재시작하므로 서비스 중단이
발생합니다. PDB/drain 실패를 강제로 우회하지 않으며 실패한 노드는 cordon 상태로 남습니다.
worker에는 Git 추적 파일만 묶은 설치본과 root-only env를 전송하며 Secret 본문은 전송하지 않습니다.

ACME는 staging 인증서의 현재 generation Ready를 확인한 뒤에만 production으로 올리고,
운영 인증서가 준비되면 HTTPS 진행값을 원본 env에 원자적으로 기록합니다. 각 전환마다
재렌더·commit/push하고 Argo의 해당 revision 동기화를 기다립니다. OpenBao 초기화·명시적
unseal, 서비스 Secret 설정, 선택한 이미지·앱 배포와 검수까지 이어집니다.

**중단 후 재실행** 시 기본 `--phase all --apply`는 완료된 TLS 단계를 유지하고 모든 노드를 다시
설정·재시작합니다. 설치기는 drain 전에 `sadp.io/install-cordoned=true`를 표시합니다. 실패한
노드는 cordon 상태로 두고, 다음 설치에서 표시를 이어받아 새 lease와 Ready를 확인한 뒤 uncordon하고
표시를 지웁니다. 운영자가 미리 건 cordon은 유지합니다. single 서버에 운영자 cordon이나
NoSchedule/NoExecute taint가 있으면 배치를 재개할 수 있는지 먼저 확인합니다.
Git commit 실패로 생성물이 dirty 상태라면 변경을 검토·정리한 뒤 재실행합니다.

완료한 노드를 건너뛰려면 control-plane에서 아래 명령으로 후보를 확인한 뒤 적용합니다.

```bash
sudo bash ./sadp --install --env-file /etc/sadp/site.env --phase all --resume
sudo bash ./sadp --install --env-file /etc/sadp/site.env --phase all --apply --resume
```

`--resume`도 etcd snapshot과 생성물 렌더·Git 반영을 수행합니다. 적용 시 노드 설정 경로의 파일,
`site.env`에서 만든 설치 환경변수, Git에 반영한 계약의 `spec`으로 지문을 계산합니다.
TLS 진행값(`ACME_STAGING_VERIFIED`, `TLS_ISSUER_MODE`, `EXISTING_GATEWAY_TLS_READY`)만 바뀌면
지문은 유지됩니다. 다른 설정 변경이 이 입력에 반영되면 모든 노드를 다시 설정합니다.
지문이 같은 완료 노드는 현재 Ready이며 cordon과 설치기 표시가 모두 없을 때 건너뜁니다.
control-plane을 건너뛰면 Squid·IdP relay 준비와 Docker 재시작도 생략합니다.
완료 기록은 `${SADP_STATE_DIR:-/var/lib/sadp}/install-progress.json`에 `0600`으로 저장합니다.
v1 기록이 있는 사이트는 v2로 갱신한 뒤 첫 적용에서 모든 노드를 다시 설정합니다.

## 설치 입력 방식 선택

### 방법 A — site.env 기반 원툴 설치

이미 사이트 값을 알고 있거나 반복 설치·자동화를 할 때 사용합니다.
`site.env`는 설치 대상의 주소·노드·정책을 기록하는 입력 파일입니다.
**아래 복사 명령은 새 파일을 만들 때만 사용하세요.** 기존 파일이 있으면 예제로 덮어쓰지 말고 편집합니다.

```bash
sudo install -d -m 0700 /etc/sadp /etc/sadp/secrets
sudo install -m 0600 environments/site.env.example /etc/sadp/site.env
sudoedit /etc/sadp/site.env
```

### 방법 B — 질문·답변형 설치

처음 설치할 때 사용합니다. Enter는 현재값 유지, `-`는 선택값 비우기입니다. 마법사는 password,
token, private key 본문을 묻지 않고 파일 경로만 받습니다.

```bash
sudo bash ./sadp --install-wizard
```

기본은 **간편 모드**입니다. 사이트 이름·앱 환경·StorageClass, OIDC claim, 설치 선택 등은
기본값 또는 기존 값을 묶어 보여 줍니다. Enter로 유지하면 개별 질문을 생략하고, `n`을 입력하면
해당 묶음을 하나씩 수정합니다. 도메인, Registry, 이미지 tag, 인증 endpoint, Secret 파일 경로는
직접 확인합니다. **OCI Registry는 컨테이너 이미지 저장소이며 OIDC 로그인 공급자와 별개입니다.**

IP·CIDR은 먼저 현재 RKE2·로컬 NIC를 조회한 뒤 제안값을 묶어서 보여 주며 **Enter로 한 번에 사용**할 수 있습니다.
내부 IP, Pod/Service CIDR, DNS, API 주소, RKE2 endpoint와 Gateway VIP/pool·Squid 주소가
대상입니다. RKE2의 단일 control-plane Node InternalIP가 로컬 NIC 주소 하나와 일치하면,
실제 Node 이름·내부 IP·NIC·prefix로 조회 기준을 잡습니다. 기존 env의 예제 hostname·IP가
틀려도 이 대조는 가능합니다. 확인된 실행 값은 출처와 함께 우선 제안하고 변경 전 값도 표시합니다.
조회하지 못한 값은 `기존값·미확인` 또는 `예제와 동일·미확인`으로 구분합니다.
Enter로 수락한 뒤에만 답변에 반영하고 해당 질문을 생략합니다. 거절하면 기존 답변을 유지한 채
수정할 수 있습니다. `--no-detect`는 사전 조회 없이 기존 env/template 값을 사용하는 경로입니다.
필수 값이 비어 있으면 직접 질문합니다. 기본값 유지도 최종 env 검증과 실제 적용 시 예제값 차단을
우회하지 않습니다.

노드 구성(single/multi), 조회로 확인하지 못한 노드 이름·NIC 역할, worker 목록·추가 보호 NIC,
공인 IP·NAT/direct 방식은 별도로 확인합니다. 공개 주소가 다른 사이트의 예제값인 채 설치되지
않도록 도메인·Registry·인증 공급자·TLS 방식·Secret 파일 경로도 계속 질문합니다.

IP·CIDR 묶음에서 `n`을 선택하면 개별 수정으로 진행합니다. 사전 조회에서 내부 NIC를 확정하지
못했다면 `ip -j address show`로 현재 호스트의 NIC·IPv4 후보를 보여 줍니다. 설치 대상
control-plane에서 실행 중이면 내부 NIC·주소와 외부 NIC를 선택하고, 제안된 hostname·IP·CIDR을
확인해 관련 질문을 생략할 수 있습니다. 여러 IPv4가 있으면 사용할 주소도 선택합니다.
후보 선택에서 Enter를 누르거나 제안값을 거절하면 직접 입력합니다. `ip`가 없거나 조회에 실패해도
수동 입력을 계속합니다. worker, 공인 IP, NAT/direct, Gateway VIP는 추측하지 않습니다.
NIC 이름은 모든 노드에서 같아야 하며,
제안된 hostname은 Kubernetes Node 이름, CIDR은 전체 노드 내부망과 일치하는지 확인합니다.

사전 조회 또는 NIC 수동 선택 뒤 기존 RKE2 클러스터를 읽어 아래 값을 **출처와 함께 한 번에 제안**합니다. 수락한 항목은
개별 질문을 생략합니다. 조회 실패·권한 부족·모호한 설정은 현재값을 유지하고 직접 질문합니다.

| 항목 | 조회 근거와 자동 제안 조건 |
| --- | --- |
| Pod CIDR | 실행 중인 control-plane의 kube-controller-manager `--cluster-cidr` |
| Service CIDR | 실행 중인 kube-apiserver `--service-cluster-ip-range` |
| Cluster DNS IP | `k8s-app=kube-dns` Service의 실제 clusterIP |
| CoreDNS upstream | 실행 중인 CoreDNS Pod이 참조하는 Corefile의 단일 내부망 IPv4 `forward .` |
| Kubernetes API 허용 주소 | `default/kubernetes` Service IP와 EndpointSlice 주소 |
| RKE2 server endpoint | 선택한 단일 control-plane Node의 실제 InternalIP |
| 추가 보호 NIC | 기존 목록에 현재 control-plane 호스트의 공인 IPv4/IPv6 NIC 후보를 추가해 확인 |

클러스터 조회는 `/var/lib/rancher/rke2/bin/kubectl`과 `/etc/rancher/rke2/rke2.yaml`을 사용하며,
선택한 control-plane 이름·IP가 실제 Node와 일치할 때만 값을 제안합니다. 다른 kubeconfig나
`127.0.0.1` 접속 주소를 서버 내부 IP로 사용하지 않습니다. 노드별 Pod CIDR을 클러스터 전체
CIDR로 추정하지 않으며, 실행 인자가 없거나 서로 다르면 직접 확인합니다.
조회한 Pod/노드 CIDR이 기존 값과 다르면 이후 `SQUID_CLIENT_CIDRS` 질문에서도 해당 대역을
포함해야 합니다. 기존 Squid 허용 범위는 자동으로 변경하지 않으며 최종 env 검증에서 포함 여부를 검사합니다.

CoreDNS가 `/etc/resolv.conf`, 복수 upstream, 여러 zone 또는 `import`를 사용하면 단일 주소로
자동 변환하지 않습니다. 조회한 DNS의 실제 worker/Pod 접근 가능 여부는 설치 검수에서 확인합니다.
보호 NIC는 역할이 지정되지 않은 후보만 표시하고 기존 목록을 자동 삭제하지 않습니다. 후보가 없으면
빈 목록으로 확정하지 않고 직접 질문합니다. 로컬 탐지는 worker NIC 상태를 검증하지 않으므로
worker의 공인 IPv6와 추가 보호 대상도 함께 확인하십시오.

```bash
# 간편 모드에서 로컬 NIC·RKE2 클러스터 조회 생략
sudo bash ./sadp --install --interactive --no-detect
# 기존처럼 모든 활성 항목을 개별 질문 (자동 조회도 생략)
sudo bash ./sadp --install --interactive --advanced
```

`--install-wizard`에도 `--no-detect`와 `--advanced`를 사용할 수 있습니다. 실행 중인 이전
마법사에는 변경이 반영되지 않으므로 새로 실행해야 합니다. 아직 저장하지 않은 답변은 재실행 시
복원되지 않습니다.

답변으로 만든 파일도 동일한 검증기를 통과해야 `/etc/sadp/site.env`에 mode `0600`으로 저장됩니다.
검증에 실패하면 종료하지 않고 오류와 관련된 항목을 표시합니다. 번호 또는 key를 골라 그 값만
수정하면 다른 답변을 유지한 채 재검증합니다. 여러 key는 쉼표로 구분하고, `?`로 key 목록,
`q`로 취소할 수 있습니다. 수정이 끝나고 검증이 통과해야 파일을 저장하고 다음 phase로 진행합니다.
취소·입력 중단·파일 저장 오류 시 기존 파일은 유지합니다. 검증 실패 답변은 파일로 자동 저장하지
않으므로 프로그램을 종료하면 아직 저장하지 않은 내용은 사라집니다.

`worker … is outside NODE_INTERNAL_CIDRS`는 worker IP가 지정한 노드 내부망에 포함되지 않는다는
뜻입니다. `WORKER_NODES`의 IP 오타인지 `NODE_INTERNAL_CIDRS`의 대역/prefix가 잘못됐는지
실제 NIC 주소와 비교하고 잘못된 항목만 수정합니다. worker 주소만 보고 CIDR을 자동 확대하지 않습니다.
CIDR을 고친 뒤에도 control-plane·worker·Squid 주소와 Squid 허용 대역이 일치해야 검증을 통과합니다.

이미 저장된 파일은 전체 질문 없이 검증·수정할 수 있습니다.

```bash
# 기존 파일의 오류만 수정·저장 (클러스터 적용 없음)
sudo bash ./sadp --install-wizard --repair --output /etc/sadp/site.env
# 오류 수정·저장 후 설치 계획까지 확인
sudo bash ./sadp --install --interactive --repair --env-file /etc/sadp/site.env
```

`--repair`는 기존 파일이 있어야 합니다. 이전 버전 마법사에서 저장에 실패하고 종료된 답변은
이 옵션으로 복구할 수 없습니다.

마법사에서 바로 계획을 보려면 다음처럼 실행할 수 있습니다.

```bash
sudo bash ./sadp --install-wizard --phase all
```

원클릭 설치 진입점에서도 질문형을 선택할 수 있습니다. `--env-file`은 답변을 저장할 경로이며,
기본값은 `/etc/sadp/site.env`입니다.

```bash
# 질문 → env 검증·저장 → 설치 계획
sudo bash ./sadp --install --interactive
# 질문 → env 검증·저장 → 실제 설치(노드 재시작 포함)
sudo bash ./sadp --install --interactive --apply
```

마법사는 worker SSH 계정, Git push token 파일, Portal 봇 token 파일, 사전 빌드 bundle도
질문합니다. Secret 파일 자체와 외부 OIDC client는 미리 준비해야 합니다. 저장 확인을 취소하거나
입력이 중단되면 설치를 실행하지 않습니다. `--install-wizard --phase all --apply`도 같은 흐름입니다.

기존 파일이 있으면 그 값을 기본 답변으로 사용합니다. 고급 `SYSTEMS`, 외부 서비스, machine-auth,
상위 SAML IdP 설정은 마법사 실행 후 [사이트 설정](site-configuration.md)에 따라 편집합니다.

## 1. 선행 조건 확인

### 관리 워크스테이션

- 저장소의 사이트 branch에 commit/push할 수 있음
- `bash`, Python 3, Git, Helm, Node.js 사용 가능([먼저 설치할 도구](#먼저-설치할-도구--docker-nodejs-helm))
- dirty worktree의 기존 변경을 구분할 수 있음

```bash
git status --short
bash ./sadp --list
helm version --short
node --version
```

### RKE2 클러스터

- single은 server 1대, multi는 server 1대 + worker N대(N >= 1)가 모두 `Ready`
- 전체 노드의 내부 NIC 이름이 같음
- Pod CIDR, Service CIDR, Cluster DNS IP가 확정됨
- control-plane에서 RKE2 kubeconfig와 kubectl 사용 가능
- 기본 StorageClass가 정확히 하나 있음
- 모든 노드의 inotify 한도가 SADP 하한 이상(`fs.inotify.max_user_instances` ≥ 8192,
  `fs.inotify.max_user_watches` ≥ 524288). Ubuntu 기본 128 인스턴스는 다른 worker가 cordon되어
  Pod가 한 노드에 몰리면 바닥나 Devtron NATS 같은 sidecar가 `too many open files`로 죽습니다.
  node phase가 `/etc/sysctl.d/90-sadp-inotify.conf`로 적용하며(재시작 없음, 기존 값이 크면 유지)
  각 노드에서 먼저 확인할 수 있습니다.

```bash
sudo bash ./sadp --install-node-sysctl            # 계획(현재값·목표값)
sudo bash ./sadp --install-node-sysctl --apply    # 적용(sysctl -p, 재시작 없음)
sudo bash ./sadp --install-node-sysctl --check
```

```bash
sudo /var/lib/rancher/rke2/bin/kubectl \
  --kubeconfig /etc/rancher/rke2/rke2.yaml get nodes -o wide

sudo /var/lib/rancher/rke2/bin/kubectl \
  --kubeconfig /etc/rancher/rke2/rke2.yaml get storageclass
```

StorageClass가 전혀 없는 테스트베드는 다음 계획을 확인한 뒤 적용합니다.

```bash
sudo bash ./sadp --install-local-path-storage
sudo bash ./sadp --install-local-path-storage --apply
```

### single 서버의 앱 배치 준비

노드 구성은 [사이트 설정](site-configuration.md#단일-노드와-멀티-노드-선택)의
`CLUSTER_MODE`와 `WORKER_NODES`로 선택합니다. single은 서버가 cordon 상태이거나
`NoSchedule`/`NoExecute` taint가 있으면 preflight가 중단됩니다.

`configure-site.py`는 single 서버 템플릿에서 SADP 기본 격리 taint를 제거합니다.
기존 RKE2 노드 설정의 `node-taint`는 일반 node phase가 자동으로 덮어쓰지 않습니다.
기존 multi 서버를 single로 전환할 때는 워커의 앱과 local-path PVC 데이터를 먼저 이전하고,
유지보수 창에서 노드 설정과 Kubernetes Node의 taint를 함께 검토해야 합니다.

렌더된 `rke/control-node/config.yaml`의 `node-taint`를 검토한 뒤 해당 키만 반영합니다.
다른 운영자 taint까지 덮어쓰지 않도록 기존 `/etc/rancher/rke2/config.yaml`과 비교합니다.

```bash
sudo bash scripts/node/install-rke2-node-config.sh --role server --include node-taint
sudo bash scripts/node/install-rke2-node-config.sh --role server --include node-taint --apply
```

위 명령이 출력한 재시작은 유지보수 창에 직접 수행합니다. RKE2 설정 변경만으로 이미 등록된
Node taint가 지워지지는 않으므로, 존재하는 SADP 격리 taint만 다음과 같이 해제합니다.
등록 후 taint 변경은 kubectl을 사용한다는 [RKE2 공식 설명](https://docs.rke2.io/advanced)을 따릅니다.
`<SERVER_NODE>`는 실제 서버 이름으로 바꿉니다. 다른 taint의 원인은 별도로 해결합니다.

```bash
sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml \
  taint node <SERVER_NODE> CriticalAddonsOnly:NoExecute-
sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml \
  taint node <SERVER_NODE> node-role.kubernetes.io/control-plane:NoSchedule-
sudo /var/lib/rancher/rke2/bin/kubectl --kubeconfig /etc/rancher/rke2/rke2.yaml \
  uncordon <SERVER_NODE>
```

single에서는 node phase를 서버 한 대에만 실행한 뒤 cluster phase를 진행합니다.
전체 종료·기동도 worker 단계를 생략하고 server의 prepare-off → off → on → resume 순서로
진행합니다. 모드 변경은 노드와 PVC를 자동으로 옮겨 주는 마이그레이션 기능이 아닙니다.

## 2. site.env와 root 전용 Secret 파일 준비

**완료 조건: 사이트 설정 검증 성공, 필요한 Secret 파일의 소유자와 권한 확인.**
`site.env`에는 주소·노드 같은 사이트 정보와 Secret 파일의 절대경로만 적습니다. 전체 key는
[site.env 예제](../environments/site.env.example)와 [사이트 설정](site-configuration.md)을
참조합니다.

Prometheus/Loki/Alloy를 설치하지 않는 사이트는 `SADP_INSTALL_MONITORING=false`로 둡니다. 이 상태로
`MACHINE_AUTH_SERVICES`에 `monitoring/...` backend를 요청하면 configure/render가 fail-close하므로,
monitoring을 켜거나 backend 입력을 제거한 뒤 다시 렌더합니다.

### root 전용 파일

| 파일 | 용도 | 권한 |
| --- | --- | --- |
| `/etc/sadp/secrets/forgejo-read-token` | Argo Git read | root, `0400` 또는 `0600` |
| `/etc/sadp/secrets/rfc2136-tsig` | DNS-01 UPDATE | root, `0400` 또는 `0600` |
| `/etc/sadp/secrets/registry-pull-dockerconfig.json` | 이미지 pull | root, `0400` 또는 `0600` |
| `/etc/sadp/secrets/registry-push-dockerconfig.json` | 이미지 push | root, `0400` 또는 `0600` |

파일을 만든 뒤 내용은 출력하지 않고 메타데이터만 확인합니다.

```bash
sudo stat -c '%U %a %n' /etc/sadp/site.env /etc/sadp/secrets/*
```

### 허용 주소 접속 테스트

Squid 자체를 처음 설치하기 전에 Squid 담당 노드가 승인된 apt mirror 또는 기존 upstream proxy에
접속할 수 있어야 합니다. 조직 방화벽에는 저장소의 Squid allowlist와 사이트에서 추가한 정확한
hostname만 요청합니다. `*` wildcard나 전체 인터넷을 열지 않습니다.

승인된 대표 주소를 실제 설치 경로와 같은 방식으로 시험합니다.

```bash
curl --fail --location --max-time 20 https://<APPROVED_APT_MIRROR>/
curl --fail --location --max-time 20 https://<APPROVED_GIT_OR_REGISTRY>/
```

기존 upstream proxy로 bootstrap한다면 그 proxy를 명시합니다.

```bash
curl --fail --location --max-time 20 \
  --proxy http://<UPSTREAM_PROXY>:<PORT> \
  https://<APPROVED_APT_MIRROR>/
```

허용되지 않은 주소가 차단되는지도 조직의 승인된 테스트 대상과 방법으로 확인합니다. 실제 내부
주소나 credential이 포함된 URL을 로그에 남기지 않습니다.

### Squid 및 네트워크 패키지 설치 준비

각 노드에서 다음 도구를 확인합니다.

```bash
command -v bash python3 curl ip ss systemctl
```

Squid 담당 노드는 `apt-get update`와 `squid` package 설치가 가능한 bootstrap 경로가 필요합니다.
실제 Squid 설정, RKE2 containerd proxy, Docker proxy, interface guard는 render 결과가 나온 뒤
5~6단계의 node phase가 적용합니다. 이 시점에 임의 설정 파일을 먼저 만들지 않습니다.

### 외부 IdP 준비

SADP는 인증 서버, realm/tenant, client, 사용자 또는 그룹을 만들지 않습니다. `site.env`에는
외부 OIDC discovery에서 확인한 공개 endpoint와 claim 이름만 기록합니다.

```dotenv
IDENTITY_SOURCE_PROTOCOL=openid
OIDC_ISSUER=https://<IDP_HOST>/<ISSUER_PATH>
OIDC_AUTHORIZATION_ENDPOINT=https://<IDP_HOST>/<AUTHORIZATION_PATH>
OIDC_TOKEN_ENDPOINT=https://<IDP_HOST>/<TOKEN_PATH>
OIDC_JWKS_URI=https://<IDP_HOST>/<JWKS_PATH>
OIDC_END_SESSION_ENDPOINT=
OIDC_GROUPS_CLAIM=groups
OIDC_CLIENT_ID_CLAIM=azp
PORTAL_OIDC_CLIENT_ID=<PORTAL_CLIENT_ID>
```

상위 IdP가 SAML만 제공하면 외부 broker를 먼저 구성하고
`IDENTITY_SOURCE_PROTOCOL=saml`로 바꿉니다. SADP에는 그 broker의 OIDC endpoint를 넣습니다.

IdP 관리자가 Portal, secure-demo, OpenBao client와 callback을 직접 등록한 뒤 client secret을
root-only 파일로 전달해야 cluster phase를 적용할 수 있습니다. 정확한 callback과 파일명은
[외부 인증 연결](identity-provider.md)을 따릅니다. 설치기는 외부 IdP 관리 API를 호출하지 않습니다.


### Portal UI 공개 빌드값

Portal 화면의 버전·링크·클러스터 표시를 사이트에 맞추려는 경우에만 사용합니다.
저장소 루트의 Git 밖 `.env`에 다음 공개값을 둡니다. 설치 입력인 `site.env`와 다른 파일입니다.

```dotenv
NEXT_PUBLIC_PAAS_VERSION=<VERSION>
NEXT_PUBLIC_PAAS_COPYRIGHT_YEAR=<YEAR>
NEXT_PUBLIC_GIT_BASE_URL=https://<GIT_HOST>
NEXT_PUBLIC_GIT_DEFAULT_ORG=<GIT_ORG>
NEXT_PUBLIC_PAAS_APP_DOMAIN=<BASE_DOMAIN>
NEXT_PUBLIC_PAAS_CLUSTER_NAME=<CLUSTER_NAME>
NEXT_PUBLIC_BAO_BASE_URL=https://<OPENBAO_HOST>
NEXT_PUBLIC_RANCHER_BASE_URL=https://<RANCHER_HOST>
```

`AUTH_SECRET`, OIDC client Secret, Forgejo/Registry token은 넣지 않습니다. 값 변경 후에는 Portal
이미지를 다시 빌드해야 합니다. 이 값은 브라우저에 전달되는 코드에 고정되므로
파일 수정이나 Argo 동기화만으로 기존 화면이 바뀌지는 않습니다.

## 3. render 계획 → 생성 → 테스트 → commit/push

**실행 위치: 사이트 설정 파일을 읽을 수 있는 작업 서버의 저장소.**
render는 설정 파일을 생성하는 단계이며 이 단계만으로 서버나 앱이 바뀌지는 않습니다.
완료 조건은 변경 검토, 전체 시험 통과, 사이트 branch에 commit/push입니다.
먼저 읽기 전용 계획을 확인합니다.

```bash
bash ./sadp --install \
  --env-file /etc/sadp/site.env \
  --phase render
```

`render`/`all`은 렌더 전에 site.env의 IdP endpoint를 실제 discovery 문서와 대조합니다
(`bash ./sadp --verify-idp --env-file /etc/sadp/site.env`와 같음). site.env `HTTPS_PROXY`가 있으면
그 proxy만 쓰고, 불일치 필드 이름만 출력합니다. IdP에 닿을 수 없는 폐쇄망에서만
`--skip-idp-verify`를 붙이며 이때 `[WARN]`이 남습니다.

사이트 branch의 깨끗한 checkout에서 생성합니다.

```bash
bash ./sadp --install \
  --env-file /etc/sadp/site.env \
  --phase render \
  --apply

git diff --check
git diff -- contracts apps argocd platform rke
bash ./sadp --test
```

생성물에 실제 Secret 값이나 다른 사이트 값이 없는지 검토한 뒤에만 commit/push합니다. node와
cluster는 현재 checkout이 `site.env`와 정확히 일치하지 않으면 중단됩니다.

## 4. Secret 없는 node bundle을 모든 노드에 배포

node bundle은 노드에서 필요한 일부 스크립트와 생성 설정만 묶은 압축 파일입니다.
checksum은 전송 중 파일이 손상되지 않았는지 확인하는 값입니다. 아래에서는 압축 파일 전체를
확인한 뒤, 압축을 풀고 내부 파일 목록도 검사합니다. single은 worker 전송을 생략합니다.

render → 전체 test/guard → diff 검토가 끝난 같은 control-plane checkout에서 bundle을 한 번만
만듭니다. 저장소 전체를 SCP하지 않습니다. bundle은 고정 allowlist의 node proxy installer,
생성 `proxy.env`, join token이 빈 server/agent template만 포함하며 `site.env`, 루트 `.env`, PEM,
private key, token, credential/state/backup은 포함하지 않습니다.

control-plane에서 생성하고 모든 worker에 archive와 checksum 두 파일만 전송합니다.

```bash
install -d -m 0700 /var/tmp/sadp-node-transfer
bash ./sadp --node-bundle --output-dir /var/tmp/sadp-node-transfer
scp /var/tmp/sadp-node-transfer/sadp-node-bundle.tar.gz \
  /var/tmp/sadp-node-transfer/sadp-node-bundle.tar.gz.sha256 \
  <WORKER_NODE_1>:/var/tmp/
scp /var/tmp/sadp-node-transfer/sadp-node-bundle.tar.gz \
  /var/tmp/sadp-node-transfer/sadp-node-bundle.tar.gz.sha256 \
  <WORKER_NODE_2>:/var/tmp/
```

control-plane의 local archive는 root-only staging으로 복사합니다.

```bash
sudo install -d -m 0700 /var/lib/sadp/node-transfer /opt/sadp-node
sudo install -m 0600 /var/tmp/sadp-node-transfer/sadp-node-bundle.tar.gz \
  /var/tmp/sadp-node-transfer/sadp-node-bundle.tar.gz.sha256 \
  /var/lib/sadp/node-transfer/
```

SCP를 받은 각 worker에서도 일반 사용자 영역에서 checksum만 확인한 뒤 root가 같은 파일을 다시
읽는 경쟁을 피하도록 먼저 root-only staging으로 복사합니다.

```bash
sudo install -d -m 0700 /var/lib/sadp/node-transfer /opt/sadp-node
sudo install -m 0600 /var/tmp/sadp-node-bundle.tar.gz \
  /var/tmp/sadp-node-bundle.tar.gz.sha256 /var/lib/sadp/node-transfer/
```

이후 control-plane과 모든 worker에서 공통으로 outer checksum → extract → inner manifest → local
plan/apply 순서로 실행합니다. mode 0700 디렉터리의 `cd`도 root shell 안에서 수행합니다.

```bash
sudo bash -c 'cd /var/lib/sadp/node-transfer && sha256sum -c sadp-node-bundle.tar.gz.sha256'
sudo bash -c 'umask 077; tar --no-same-owner -xzf /var/lib/sadp/node-transfer/sadp-node-bundle.tar.gz -C /opt/sadp-node'
sudo bash -c 'cd /opt/sadp-node/sadp-node-bundle && sha256sum -c MANIFEST.sha256'
sudo bash /opt/sadp-node/sadp-node-bundle/sadp --install-containerd-proxy
sudo bash /opt/sadp-node/sadp-node-bundle/sadp --install-containerd-proxy --apply
```

모든 노드가 같은 outer digest를 사용해야 합니다. join token과 `site.env`는 bundle로 옮기지 않고
각 노드의 기존 root-only 경로에 유지합니다. 다음 표를 채워 한 노드라도 빠지면 설치 완료로
보고하지 않습니다.

| expected node | 전송 완료 | outer checksum | inner manifest | local plan/apply/check | restart 후 Ready |
| --- | --- | --- | --- | --- | --- |
| `<CONTROL_PLANE_NODE>` |  |  |  |  |  |
| `<WORKER_NODE_1>` |  |  |  |  |  |
| `<WORKER_NODE_2>` |  |  |  |  |  |

신규 노드/초기 설치에는 이 bundle SCP 절차가 필수입니다. 이미 실행 중인 cluster의 proxy drift만
고치면 [네트워크 Runbook](network-egress.md)의 중앙 DaemonSet plan/apply를 우선 사용할 수 있습니다.

## 5. Squid 담당 노드부터 node phase 적용

**실행 위치: `SQUID_INTERNAL_IP`를 가진 노드.** 다른 노드의 이미지 다운로드 등이 이 프록시를
사용하므로 먼저 준비합니다. 완료 조건은 Squid 설치 상태와 허용·차단 통신 검사 통과입니다.

전체 노드는 같은 Git revision과 같은 `/etc/sadp/site.env`를 사용합니다. `SQUID_INTERNAL_IP`를 가진
노드에서 먼저 계획과 적용을 실행합니다.

```bash
sudo bash ./sadp --install \
  --env-file /etc/sadp/site.env \
  --phase node

sudo bash ./sadp --install \
  --env-file /etc/sadp/site.env \
  --phase node \
  --apply
```

node phase는 Squid package와 계약 설정을 먼저 적용한 뒤 RKE2 설정, NIC identity, interface guard,
containerd proxy를 적용합니다. 설치 직후 허용·차단 경로를 검증합니다.

```bash
sudo bash ./sadp --install-squid --check
bash ./sadp --verify-squid
```

검증이 실패하면 다른 노드로 진행하지 않습니다.

## 6. 나머지 노드 적용과 수동 재시작

**실행 위치: 설정·재시작은 각 노드, 클러스터의 Node 상태 확인은 control-plane.**
drain은 기존 Pod를 안전하게 비우는 작업이고, uncordon은 새 Pod 배치를 다시 허용하는 작업입니다.
어느 노드가 실패하면 그 노드를 복구하기 전에는 다음 노드를 재시작하지 마세요.

개별 phase로 설치할 때 control-plane과 각 worker에서 같은 node 계획·적용 명령을 실행합니다.
이 개별 단계는 RKE2와 Docker를 자동 재시작하지 않습니다. 통합 all은 위 절차를 자동 수행합니다.

권장 순서는 다음과 같습니다.

1. worker 한 대를 drain합니다.
2. 그 노드에서 `rke2-agent`를 재시작합니다.
3. Node와 Canal Ready를 확인한 뒤 uncordon합니다.
4. 다른 worker를 반복합니다.
5. 유지보수 창에서 control-plane의 `rke2-server`를 재시작합니다.
6. control-plane의 Docker를 재시작하고 proxy를 확인합니다.

```bash
sudo systemctl restart docker
sudo bash ./sadp --install-docker-proxy --check
```

모든 노드가 Ready가 되기 전에는 cluster phase로 넘어가지 않습니다.

각 노드에서 재시작 뒤 bundle의 local check까지 수행합니다.

```bash
sudo bash /opt/sadp-node/sadp-node-bundle/sadp --install-containerd-proxy --check
```

## 7. control-plane cluster phase

**실행 위치: control-plane.** cluster 단계는 인증서·Gateway·Secret 공급·GitOps 같은
공통 서비스를 설치합니다. 모든 노드가 Ready인 것을 확인한 뒤 계획을 읽고 적용합니다.

```bash
sudo bash ./sadp --install \
  --env-file /etc/sadp/site.env \
  --phase cluster

sudo bash ./sadp --install \
  --env-file /etc/sadp/site.env \
  --phase cluster \
  --apply
```

cluster phase는 다음 순서를 강제합니다.

1. Squid의 허용·차단 egress 재검증
2. StorageClass 준비, 계약의 1+N 노드 topology와 모든 Linux node의 digest 고정 CRI pull preflight
3. Docker daemon proxy 계약 확인
4. Prometheus/Loki/Alloy 이미지를 모든 노드에 선배포
5. Devtron과 번들 Argo CD 확인, 완전 부재 시 고정 버전 설치
6. RFC2136 TSIG Secret 적용
7. Argo repository, AppProject, app-of-apps bootstrap
8. child Application 생성 대기
9. 노출 YAML의 Namespace/HTTPRoute backendRef를 parser로 읽어 누락 Namespace 선행 생성
10. SADP 기반 플랫폼 설치: cert-manager Ready → controller node의 authoritative DNS TCP/UDP 53
    preflight → wildcard Certificate/Secret Ready → Gateway/OpenBao 기반 리소스
11. TLS 완료 상태와 실제 Certificate/Gateway가 모두 일치할 때만 외부 OIDC/OpenBao 소비 설정
12. Gateway HTTPS Accepted/Programmed와 Service 443 → OpenBao Pod 내부 discovery
    HTTPS 200/JSON/issuer 일치 → `auth/oidc/config` 적용과 안전한 설정 검증

다른 Devtron 버전이나 불완전한 기존 설치는 자동 덮어쓰지 않고 중단합니다.

### CRI pull이 지역별 registry redirect에서 차단될 때

preflight에서 `ImagePullBackOff`와 `Forbidden`/`403`이 함께 나오면
Squid 호스트에서 고정 이미지의 redirect 경로와 새 차단 로그를 대조합니다.
설치에 사용한 상류 env 경로를 plan/apply 양쪽에 전달합니다.

```bash
sudo bash ./sadp --discover-registry-egress --env-file /etc/sadp/site.env
# 출력된 후보를 검토한 뒤 적용
sudo bash ./sadp --discover-registry-egress --env-file /etc/sadp/site.env --apply
```

**탐지 단계는 기본 90초로 제한하며 조회 단계·호스트·경과 시간을 표시합니다.**
control-plane에서는 Linux 노드의 아키텍처를 조회하고 해당 manifest와 config/layer만 검사합니다.
개별 네트워크 대기는 10초이며 DNS 조회나 연속 응답으로 탐지가 길어져도 전체 탐지 제한에 도달하면
실패로 끝납니다. 제한을 늘려야 하면 plan/apply 양쪽에 `--timeout 180`처럼 초 단위로 지정합니다.
시간 초과까지의 부분 결과로 허용 목록을 바꾸지 않습니다.

Squid가 별도 호스트이면 기본값은 그 호스트의 로컬 아키텍처입니다. 클러스터의 노드와 다르거나
여러 아키텍처를 쓰면 `--architectures amd64,arm64`처럼 실제 Linux 노드의 아키텍처를 모두 지정합니다.
API 조회에 실패하면 로컬 값으로 조용히 대체하지 않고 중단합니다.
`--apply`도 탐지를 처음부터 다시 수행하며 Squid 적용과 실제 CRI 검사는 90초 탐지 제한과 별도입니다.
로컬 control-plane의 CRI 검사는 최대 180초의 DaemonSet rollout 대기를 포함합니다.
`--apply` 없는 탐지는 설정을 변경하지 않으므로 필요하면 `Ctrl+C`로 중단할 수 있습니다.

생성물 불일치가 나오면 `bash ./sadp --render-network --check`로 파일 목록을 확인하고
상류 env·계약·생성물을 동기화합니다. 설치된 Squid 설정 불일치는 Squid 적용이 별도로 필요합니다.
기존 worktree 변경을 검토한 경우에만 적용 명령에 `--allow-dirty`를 추가합니다.
추가된 env·계약·생성물도 사이트 설정 변경으로 보관하고, Git 관리 파일은 검토 후 사이트 branch에
commit/push합니다. 이 명령은 자동 commit/push나 RKE2 재시작을 하지 않습니다.

Squid가 별도 호스트라면 적용 후 control-plane에서 다음 명령을 실행해야 검증이 완료됩니다.

```bash
sudo bash ./sadp --preflight --image-pull-only
```

허용 후보의 범위와 동기화·실패 복구 절차는
[redirect 자동 탐지](network-egress.md#고정-이미지의-redirect-자동-탐지)를 따릅니다.
Squid reload 완료 뒤 보조 proxy 검사가 실패해도 control-plane에서는 실제 CRI 검사를 이어갑니다.
모든 Linux 노드의 pull이 성공하면 최종 통과합니다. 이미 허용 목록 적용을 마친 상태라면
탐지부터 반복하지 말고 위 `--preflight --image-pull-only`로 실제 pull을 먼저 확인합니다.

### 외부 image archive를 다시 동기화할 때

cluster phase가 사용하는 운영 목록과 단일 진입점은 다음과 같습니다. `docker pull`, `docker save`,
기존 archive 반복 import로 우회하지 않습니다.

```bash
sudo bash ./sadp --sync-images \
  --image-list platform/monitoring/images.txt
```

정상 순서는 모든 Kubernetes Linux node의 `operatingSystem/architecture` 확인 → RKE2 containerd의
전용 임시 Namespace에서 각 image/platform의 원본 content fetch → OCI export → `manifest.json`의 Config/Layers와
모든 `blobs/sha256/*` 재계산 → 모든 Linux node에 동일 archive 전송 → 해당 node platform import →
각 예상 ref의 `ctr images check --quiet` complete 확인 → loader/Namespace 정리입니다. archive 검증이
끝나기 전에는 DaemonSet을 만들거나 node로 한 바이트도 보내지 않습니다.

`stage=pull`은 `ctr content fetch --skip-metadata --platform`으로 원본 content를 확보하는 단계입니다.
`ctr images pull`은 기존 unpack snapshot을 재사용하면서 원본 압축 layer 다운로드를 생략할 수 있어,
성공 직후에도 export에서 `content digest ... not found`가 발생할 수 있습니다. 전송용 content는
unpack 없이 fetch하며 node에서 import한 뒤 complete를 확인합니다. 이 문제를 수정한 뒤에는 위
이미지 동기화 명령만 재실행하면 됩니다. `--install --phase all --apply`를 반복하면 노드 drain과
RKE2 재시작까지 다시 수행하므로 이미지 단계 재검증에 사용하지 않습니다.

platform을 지정한 containerd export에도 원본 multi-platform index는 남습니다.
archive 검증은 각 이미지마다 모든 Linux node architecture의 manifest·config·layer가 있는지
확인하며, index에만 남은 미선택 architecture의 manifest blob은 요구하지 않습니다.
archive에 실제로 담긴 모든 blob의 digest는 platform과 무관하게 검사합니다.
구버전에서 미선택 manifest 누락으로 격리했다면 수정본으로 `--sync-images --image`를 다시
실행합니다. 격리 archive를 직접 import하거나 검증을 생략하지 않습니다.

`stage=pull` 실패에는 원문 응답 대신 `reason`, `exit`, `attempt`, `timeout`이 표시됩니다.
기본은 image/platform별 시도당 300초, 최대 3회입니다. 원인을 좁힐 때는 control-plane에서
실패한 고정 이미지 하나만 1회·60초로 검사할 수 있습니다. 성공하면 해당 이미지의 검증·전송까지
수행하는 명령이므로 검사 전용 명령은 아닙니다.

```bash
sudo env SADP_IMAGE_PULL_ATTEMPTS=1 SADP_IMAGE_PULL_TIMEOUT=60 \
  bash ./sadp --sync-images --image '<FAILED_IMAGE_REF>'
```

`access-denied`/`http-403`은 Squid의 해당 요청 `TCP_DENIED`와 registry 권한을, `http-5xx`는 proxy/upstream
응답을 확인합니다. `pull-timeout`은 설정한 시도 시간 초과, `network-timeout`/`tls-timeout`은
연결 지연, `dns`는 이름 해석, `tls-certificate`는 인증서 검증 문제입니다. URL의 digest 숫자는
상태 코드로 세지 않습니다. 고정 pause 이미지의 CRI 성공만으로 다른 이미지 경로까지 검증되지는
않습니다. 오류 원문·환경값·서명 query는 공유하지 않습니다.

임시 loader는 이미 모든 node에서 Ready인 RKE2 Canal image를 `IfNotPresent`로 재사용하고 Linux
selector, 모든 taint toleration, service account token 차단을 적용합니다. privileged와 RKE2 bin 및
containerd socket hostPath는 검증 archive를 import하는 동안만 필요하며 성공·실패·signal에서
DaemonSet을 삭제합니다. digest 입력은 원 digest와 같은 target임을 확인한
`:sadp-sha256-<digest>` alias로 export하므로 workload는 출력된 alias를 참조합니다.

검증 archive와 checksum을 사고 분석용으로 남길 때만 `--keep-archive`를 추가합니다. 둘은 mode
`0600`, 상위 상태 디렉터리는 `0700`입니다. 검증에 실패한 archive는 root-only quarantine으로
옮기며 node 전송에 재사용하지 않습니다.

## 8. staging → production TLS 진행값 반영

이 절은 **ACME 인증서를 단계별로 발급하는 사이트**에 해당합니다.
staging은 DNS 발급 경로를 시험하는 환경이고, production은 브라우저가 신뢰하는 운영 인증서를
발급하는 환경입니다. 통합 `all --apply`는 실제 상태를 확인하며 아래 진행값을 자동 갱신합니다.

TLS 진행값은 설정이 아니라 완료한 단계의 기록입니다. cluster가 앞서 있는데 `site.env`가 뒤처지면
다음 render가 HTTPS 경로를 과거 상태로 되돌릴 수 있습니다.

### staging 발급 확인 후

```dotenv
ACME_STAGING_VERIFIED=true
TLS_ISSUER_MODE=production
```

3단계의 render → test → commit/push를 반복하고 cluster phase를 다시 실행합니다.

### production wildcard Secret Ready 후

```dotenv
EXISTING_GATEWAY_TLS_READY=true
```

다시 render → test → commit/push → cluster를 실행합니다. HTTPS listener와 HTTP → HTTPS redirect가
활성화됩니다. 상세 절차는 [DNS-01 Runbook](letsencrypt-dns01.md)을 따릅니다.

## 9. 서비스 초기화·앱 배포

**실행 위치: control-plane.** 이 단계에서는 HTTPS 경로 위에 Secret 공급과 기본 앱을 준비합니다.
OpenBao가 sealed라면 잠겨 있어 Secret을 제공할 수 없으므로, 안내된 잠금 해제(unseal)를 먼저 완료하세요.

`EXISTING_GATEWAY_TLS_READY=true`인 cluster phase는 다음 작업을 이어서 실행합니다.

- SADP 이미지 build와 전체 노드 import
- 외부 OIDC client secret을 OpenBao→ESO 경로에 연결
- OpenBao 초기화, auth, KV 정책 수렴
- ESO와 Reloader 확인
- hello, secure-demo, Portal 배포
- Portal 인증과 핵심 acceptance

`SADP_INSTALL_MONITORING`, `SADP_BUILD_IMAGES`, `SADP_DEPLOY_APPS`, `SADP_RUN_VERIFY`로 선택할 수
있습니다. 정상 설치에서는 개별 스크립트를 임의 순서로 다시 조합하지 않습니다.

### OpenBao OIDC 순서와 단계 재실행

통합 설치는 아래 순서를 건너뛰지 않습니다. 앞 단계가 실패하면 뒤 단계는 실행하지 않으며,
`EXISTING_GATEWAY_TLS_READY=true`라는 입력만으로 성공 처리하지 않습니다.

```text
cert-manager controller Ready
  → controller가 실제 배치된 node의 authoritative DNS TCP/UDP 경로
  → wildcard Certificate Ready와 대상 TLS Secret 존재
  → Gateway HTTPS listener Accepted=True, Programmed=True
  → Envoy Gateway Service 443 존재
  → OpenBao Pod 내부 discovery HTTPS 200와 JSON parse
  → discovery issuer == 계약 외부 OIDC issuer
  → OpenBao auth/oidc/config 멱등 적용
  → Secret을 제외한 공개 설정과 user role 재검증
```

DNS-01이 특정 node에서만 가능하면 생성 Deployment를 patch하지 않습니다.
`site.env`의 `CERT_MANAGER_NODE_PLACEMENT=control-plane`을 선택하고 render → test → commit/push로
`nodeSelector`와 control-plane taint `toleration`을 생성한 뒤 아래 plan/apply를 실행합니다.

```bash
sudo bash ./sadp --preflight-dns01
sudo bash ./sadp --preflight-dns01 --apply
```

일반 인터넷 DNS 질의 성공은 이 검사를 대신하지 않습니다. probe는 실제 Ready controller Pod의
node마다 host network에서 RFC2136 authoritative endpoint의 TCP 연결과 UDP SOA authoritative
응답을 확인하고 삭제됩니다. 실패 출력은 node, `authoritative-dns`, `no-route|timeout|refused`만
남기며 목적지 주소나 DNS 응답 본문을 출력하지 않습니다.

OIDC 단계만 다시 실행할 때는 전체 설치를 반복하지 않습니다. 첫 명령은 실제 preflight만 수행하고,
두 번째 명령도 같은 preflight를 다시 통과한 뒤에만 설정을 적용합니다.

```bash
sudo bash ./sadp --configure-openbao-oidc
sudo bash ./sadp --configure-openbao-oidc --apply
```

기존 설정이 정상이면 공개 필드 일치만 보고하며 client Secret은 읽거나 출력하지 않습니다. 적용은
root-only client Secret 파일을 stdin JSON으로 다시 보내 동일 상태로 수렴합니다. 최종 `[OK]`는
공개 OIDC 설정과 최소 권한 `user` role을 다시 읽은 안전 검증 결과입니다. 실제 브라우저 로그인이
가능한 유지보수 창에서는 OpenBao UI의 외부 OIDC 로그인을 추가 확인합니다.

대표 `error checking oidc discovery URL`은 원인 자체가 아니라 OpenBao API의 요약입니다. 새
preflight의 원인별 조치는 다음과 같습니다.

| 증상 | 원인 판별 | 복구 |
| --- | --- | --- |
| DNS 해석 실패 | OpenBao Pod의 issuer host 조회 실패 | CoreDNS split-horizon과 Gateway VIP 레코드를 복구 |
| TLS 인증서/CA 오류 | HTTPS client의 certificate/TLS 검증 실패 | wildcard SAN·신뢰 체인·만료와 Pod CA trust를 복구 |
| Gateway listener 미준비 | `Accepted`/`Programmed`가 `True`가 아님 | listener condition과 renderer/Argo drift를 복구 |
| 인증서 Secret 없음 | Certificate `spec.secretName` 대상이 없음 | DNS-01/Certificate Ready를 먼저 복구; Secret 본문은 출력하지 않음 |
| cert-manager DNS-01 route 실패 | controller node probe가 `no-route`, `timeout`, `refused` | node 방화벽/route와 placement 계약을 고친 뒤 DNS preflight부터 재실행 |
| OIDC issuer 불일치 | HTTP 200 JSON의 `issuer`가 계약과 정확히 다름 | 외부 IdP discovery와 계약 issuer를 byte-for-byte 수렴(끝 `/` 포함, 정규화하지 않음) |
| `StatefulSet 템플릿에 oidc-preflight 컨테이너가 없음` | 생성물 또는 Argo 동기화 누락 | `platform/openbao/proxy-values.yaml`과 Argo `openbao` Application Synced revision 확인 |
| `OnDelete라 기존 Pod ...가 새 템플릿으로 교체되지 않음` | Pod `controller-revision-hash` ≠ StatefulSet `updateRevision` | 유지보수 창에서 Pod만 삭제(PVC 유지) 후 `sudo bash ./sadp --unseal-openbao --apply`; [OnDelete Pod 교체](recovery.md#ondelete-pod-교체). 자동 삭제하지 않음 |
| `oidc-preflight 컨테이너가 준비되지 않음(waiting.reason=...)` | 이미지 pull 실패 등 컨테이너 대기 | 출력된 `sudo bash ./sadp --sync-images --image <IMAGE>` 실행 후 재시도 |
| `exec 대상 ... 컨테이너가 Pod에 없음` / `exec 권한 거부` / `kubelet exec 연결 실패` | exec 오류 분류(원문은 출력하지 않음) | Pod revision, `pods/exec` RBAC, 노드 kubelet 10250 경로 순서로 확인 |

상세 복구 순서는 [복구 Runbook](recovery.md#9-openbao-oidc-discovery-오류-복구)을 따릅니다.

OpenBao의 외부 OIDC 통신은 계약의 Squid를 사용합니다. `render-network.py`가
`platform/openbao/proxy-values.yaml`에 프록시 환경과 내부 통신용 `NO_PROXY`를 생성하며,
Argo의 OpenBao Application이 기본 values 뒤에 병합합니다. 같은 Pod의 `oidc-preflight`
curl 컨테이너가 동일한 프록시로 discovery HTTPS/JSON/issuer를 검사합니다. BusyBox wget은
HTTPS CONNECT 검사에 사용하지 않습니다. curl 컨테이너는 OpenBao 데이터·TLS Secret 볼륨을
마운트하지 않으며, 자체 시스템 CA로 외부 IdP를 검증합니다.

기존 설치에 이 변경을 반영할 때는 사이트 env로 재렌더한 생성물을 **Argo가 참조하는 Git
브랜치에 반영**하고 OpenBao Application이 동기화됐는지 먼저 확인합니다. curl 이미지 버전은
`versions.lock.yaml`의 `platform.oidcProbeCurl`로 고정됩니다. 폐쇄망에서는 `--sync-images
--image <LOCKED_CURL_IMAGE>`로 먼저 모든 노드에 공급할 수 있습니다.
OpenBao Chart의 StatefulSet은 `OnDelete`이므로 Git 동기화만으로 기존 Pod가 교체되지 않습니다.
유지보수 중 복구 재료가 준비된 상태에서 새 StatefulSet 템플릿의 `oidc-preflight`와 프록시 설정을
확인한 뒤 기존 `openbao-0`을 정상 삭제하여 재생성하고, 아래 명시적 unseal을 수행합니다.
PVC나 초기화 파일은 삭제하지 않습니다. 재생성 직후 sealed이면 Ready가 되지 않으므로
Ready를 기다리기 전에 unseal합니다. RKE2 재시작은 필요하지 않습니다.

OpenBao가 최초 initialized된 직후 또는 재기동 뒤 sealed이면 cluster phase는 ExternalSecret을
기다리지 않고 의도적으로 중단합니다. control-plane에서 복구 재료를 사용하지 않는 plan을 먼저
확인하고, sealed일 때만 명시적으로 적용합니다.

```bash
sudo bash ./sadp --unseal-openbao
sudo bash ./sadp --unseal-openbao --apply
```

이미 unsealed이면 두 번째 명령은 생략합니다. unseal 성공 뒤 같은 Git revision에서 원래 cluster
phase를 다시 실행합니다. bootstrap 순서는 다음과 같이 고정됩니다.

최초 설치에서 초기화 단계를 별도로 실행하려면 다음 명령을 사용합니다. 이 명령은 OpenBao
초기화와 복구 재료 저장까지만 수행하며, 기존 초기화 재료가 있으면 보존합니다. 사전 발급한
OIDC client Secret 파일은 이 단계에서도 필요합니다. 이어서 위의 명시적 unseal을 수행하고
`--init-only` 없이 bootstrap을 실행하면 정책과 KV 설정을 진행합니다.

```bash
sudo bash scripts/cluster/bootstrap-testbed-services.sh --init-only
```

`TLS_SOURCE=provided` 사이트에서는 Squid 검사도 사용하지 않는 외부 ACME directory의
접속을 요구하지 않습니다. Squid 설정 일치·서비스·listener 검사는 계속 수행합니다.

내부 서비스용 CA에는 제공 인증서 사이트도 cert-manager가 필요합니다. 플랫폼 설치기는
controller뿐 아니라 webhook·cainjector 롤아웃을 기다리고, 내부 CA manifest의 서버 dry-run으로
실제 admission API가 응답하는지 확인한 뒤 진행합니다. webhook 연결 오류는 제한된 횟수로
재시도하며 대기 상황을 출력합니다. manifest 자체의 검증 오류는 즉시 중단합니다.

```text
OpenBao Pod Running
  → initialized/sealed 검사
  → 명시적 unseal
  → active endpoint와 Pod Ready
  → SecretStore/ClusterSecretStore Ready
  → ExternalSecret force-sync
  → ExternalSecret Ready
  → 대상 Secret 객체 존재
  → 소비 workload rollout
```

`error: timed out waiting for the condition on externalsecrets/<EXTERNAL_SECRET_NAME>`은 설치 성공이
아니라 `Ready=True`에 도달하지 못한 실패입니다. 원인이 OpenBao seal이면 ESO provider가 HTTP 503
`Vault is sealed`를 받고 Store가 일시적으로 Ready가 아닐 수 있습니다. 설치 스크립트는 timeout
한 줄 대신 ExternalSecret/Store의 Ready status·reason·message, 자동 판별한 Store kind/name과 대상
Secret 객체 존재 여부만 출력합니다. Secret data는 읽거나 출력하지 않습니다. 상세 복구는
[복구 Runbook](recovery.md#7-openbao-sealexternalsecret-timeout-복구)을 따릅니다.

### control-plane 운영 코드 배포

Git을 사용할 수 있으면 변경을 검토해 commit/push한 뒤 control-plane에서 동일 revision을
checkout합니다. worker에는 Kubernetes API/OpenBao/ESO manager와 unseal 명령을 배포하지 않습니다.

```bash
git rev-parse HEAD
git push <REMOTE> <BRANCH>

# control-plane
git fetch <REMOTE>
git checkout <REVISION>
test "$(git rev-parse HEAD)" = '<REVISION>'
```

Git 전송을 사용할 수 없을 때만 저장소 전체 대신 코드 allowlist의 운영 overlay를 만듭니다. 이
archive에는 `site.env`, 루트 `.env`, OpenBao 초기화 파일, root token, unseal key, credential,
state, backup, 인증서와 private key가 들어가지 않습니다.

생성 서버:

```bash
bash ./sadp --ops-bundle --output-dir /var/tmp/sadp-transfer
scp /var/tmp/sadp-transfer/sadp-ops-bundle.tar.gz \
  /var/tmp/sadp-transfer/sadp-ops-bundle.tar.gz.sha256 \
  <CONTROL_PLANE>:/var/tmp/
```

대상 control-plane의 기존 `/opt/sadp` checkout 위에 같은 경로로 적용합니다.

```bash
sudo install -d -m 0700 /var/lib/sadp/transfer /opt/sadp
sudo install -m 0600 /var/tmp/sadp-ops-bundle.tar.gz \
  /var/tmp/sadp-ops-bundle.tar.gz.sha256 /var/lib/sadp/transfer/
sudo bash -c \
  'cd /var/lib/sadp/transfer && sha256sum -c sadp-ops-bundle.tar.gz.sha256'
sudo bash -c \
  'umask 077; tar --no-same-owner -xzf /var/lib/sadp/transfer/sadp-ops-bundle.tar.gz \
   -C /opt/sadp'
sudo bash -c 'cd /opt/sadp && sha256sum -c MANIFEST.sha256'
```

이 OpenBao/ESO 변경은 control-plane 전용이므로 worker SCP는 불필요합니다. node 공통 스크립트도
함께 바뀐 별도 변경에서는 `--node-bundle`로 만든 하나의 archive digest를 control-plane과 모든
server/worker에 동일하게 배포하고 각 노드에서 검증합니다.

## 10. acceptance와 인수인계

acceptance는 설치 결과 검수입니다. 파일이 만들어졌는지만 보지 않고 실제 접속·인증·Secret
공급 상태를 확인합니다. control-plane에서 아래 명령을 실행하고 실패 항목을 해결합니다.

```bash
sudo bash ./sadp --verify-portal-auth
sudo bash ./sadp --verify-testbed
```

브라우저에서는 공개 앱이 미로그인 상태로 열리는지, SSO 앱과 Portal이 외부 OIDC 로그인 뒤 열리는지,
internal 앱에 외부 Route가 없는지 확인합니다.

인수인계에는 다음만 기록합니다.

- site/cluster 이름과 배포 Git revision
- Portal과 관리 서비스 주소
- 운영 담당자와 장애 연락 경로
- `site.env`와 root 전용 파일의 보관 위치·소유자
- token·인증서 회전 일정
- 마지막 백업·복원 시험과 acceptance 결과

Secret 본문은 인수인계 문서에 복사하지 않습니다. 설치 뒤 운영은
[관리자 가이드](administrator-guide.md)를 따릅니다.

## 사이트 저장소 운영

사이트 저장소는 원본 SADP 저장소의 코드에 사이트 생성물(계약, `platform/**`, `apps/**/values-*.yaml`)을
더한 branch입니다. 생성물은 손으로 고치지 않고 사이트 `site.env`로 다시 만듭니다.

최초 한 번 원본을 upstream remote로 둡니다.

```bash
git remote add upstream https://github.com/KREONET/SADP.git
git fetch upstream
```

원본 변경을 받을 때마다:

```bash
git fetch upstream
git merge upstream/main
python3 scripts/site/configure-site.py --env-file /etc/sadp/site.env --write --allow-dirty
bash ./sadp --test
git diff -- contracts apps argocd platform rke     # 사이트 값이 바뀐 것이 맞는지 검토
git commit -am "merge upstream and re-render site outputs"
git push
```

충돌 해결 규칙:

- **코드(scripts/, charts/, docs/ 등)**: upstream 쪽을 택합니다. 사이트에서 고친 코드는 원본에 먼저 올립니다.
- **생성물**: 어느 쪽이든 고르고 위 `--write`로 덮어씁니다. 손으로 병합하지 않습니다.
- **`environments/site.env.example`**: upstream 쪽을 택하고, 새로 생긴 key를 `/etc/sadp/site.env`에 옮깁니다.

Portal UI 코드가 바뀐 merge(예: 주소창의 `/portal` 제거)는 Argo 동기화만으로 반영되지 않습니다.
이미지를 다시 만들어 모든 노드에 넣고 Pod를 재시작합니다.

```bash
sudo bash ./sadp --build-images
sudo bash ./sadp --deploy-apps \
  --registry-pull-dockerconfig <SADP_REGISTRY_PULL_DOCKERCONFIG> \
  --registry-push-dockerconfig <SADP_REGISTRY_PUSH_DOCKERCONFIG>
sudo bash ./sadp --verify-portal-auth
sudo bash ./sadp --verify-testbed     # 비로그인 / 200, /portal -> / 308 확인
```

`--write` 결과에 `platform/network/idp-relay/haproxy.cfg`, `platform/network/squid/squid.conf`,
`platform/dns/rke2-coredns-config.yaml` 변경이 있으면 클러스터에도 반영합니다.

```bash
sudo bash ./sadp --install-squid --skip-package-install    # Squid 설정이 바뀐 경우(Squid 호스트)
sudo bash ./sadp --install-idp-relay --apply               # relay 설정이 바뀐 경우(Squid 호스트)
sudo bash ./sadp --doctor --env-file /etc/sadp/site.env    # 반영 후 단계 확인
sudo bash ./sadp --verify-testbed
```

## 설치가 멈췄을 때

| 증상 | 의미 | 다음 확인 |
| --- | --- | --- |
| 어디서 막혔는지 모름 | 여러 단계가 함께 실패 | `sudo bash ./sadp --doctor --env-file /etc/sadp/site.env`가 처음 막힌 단계와 `[NEXT]`를 출력 |
| 예제 domain/IP 적용 거부 | 문서용 값이 남음 | [사이트 설정](site-configuration.md) |
| Portal 503 / `deployment-requests -> 503` | ExternalSecret에 `FORGEJO_BOT_TOKEN`이 없음 | `sudo bash scripts/cluster/install-portal-backend.sh --token-only --forgejo-token-file <SADP_PORTAL_FORGEJO_TOKEN_FILE>` |
| `Portal 예전 /portal 주소가 / 로 이동하지 않음` | Portal 이미지가 `/portal` 제거 이전 버전 | `--build-images` → `--deploy-apps`(위 "사이트 저장소 운영") |
| Portal을 루트 도메인으로 옮긴 뒤 접속·로그인 실패 | 인증서 SAN, A 레코드, IdP redirect URI 중 누락 | [Portal을 루트 도메인에 두기](site-configuration.md#portal을-루트-도메인에-두기) |
| `Portal 외부 OIDC 인증 흐름` FAIL, `[CAUSE] ... fetch-failed` | Portal Node fetch가 proxy를 쓰지 않아 IdP에 못 닿음 | `IDP_RELAY_ENABLED=true` 후 render → relay 설치 → `--deploy-apps`(Portal NetworkPolicy에 relay:443 추가) |
| `rollout이 멈춤` + `taint node-role.kubernetes.io/control-plane` | 새 Pod가 control-plane taint로 Pending, 옛 Pod가 트래픽을 받아 겉으로 정상 | direct 모드 Envoy는 `render-exposure.py` 재렌더(toleration 포함) 후 노출 리소스 동기화 |
| `Devtron Helm release가 있지만 ... Ready가 아님` + `노드 ... inotify 한도 부족` | NATS reloader가 `too many open files`로 죽어 Service DNS가 비고 나머지가 CrashLoop | [inotify 복구](recovery.md#11-devtronnats-reloader-too-many-open-files) |
| `이 노드에 외부 IdP로 가는 route가 없는데 IDP_RELAY_ENABLED=false` | 내부망 전용 worker | site.env `IDP_RELAY_ENABLED=true` → render → node phase 재실행 |
| `IdP discovery 불일치 필드: <FIELD>` | site.env IdP 값이 실제 discovery와 다름(끝 `/` 포함) | discovery 문서에서 해당 필드를 그대로 복사해 site.env를 고친 뒤 `bash ./sadp --verify-idp --env-file <SITE_ENV>` |
| `host differs from the OIDC_ISSUER host` / `contains the ..._CLIENT_ID value` | endpoint 붙여넣기 오류(오프라인 검출) | 해당 변수를 discovery 문서에서 다시 복사; 실제 다른 IdP 호스트면 `OIDC_ENDPOINT_HOSTS` |
| `IdP discovery: ... 연결 실패` / `CONNECT를 거부` | 설치 호스트에서 IdP에 닿지 못함 | site.env `HTTPS_PROXY`와 Squid allowlist 확인. 폐쇄망이면 `--skip-idp-verify`(`[WARN]` 기록) |
| `--env-file is required` | site.env 자동 탐색 없음 | 출력된 후보(`environments/site.env`, `/etc/sadp/site.env`) 중 이 사이트의 상류를 명시 |
| secure-demo SecurityPolicy `Accepted=False`(`no route to host`) | Envoy Gateway는 proxy 없이 IdP에 직접 접속하는데 worker에 외부 route가 없음 | site.env `IDP_RELAY_ENABLED=true` 후 render → Squid 노드 `--install-idp-relay --apply`/`--check` → CoreDNS 적용 → envoy-gateway 재시작. [IdP SNI relay](network-egress.md#외부-idp-sni-relay) |
| `[WARN] openbao/<STS>: updateStrategy=OnDelete라 Pod ...가 옛 revision` | 템플릿 변경이 기존 Pod에 미반영 | [OnDelete Pod 교체](recovery.md#ondelete-pod-교체) |
| 생성물이 env와 다름 | render 결과 미반영 | 3단계 diff와 commit/push |
| hostname을 찾지 못함 | 노드 이름 불일치 | `hostname -s`, `WORKER_NODES` |
| Squid 허용 주소 실패 | bootstrap/allowlist/daemon 문제 | [네트워크](network-egress.md) |
| `RKE2 embedded containerd 프로세스가 정확히 하나가 아님` | embedded 프로세스 판별 실패 | 일반 containerd와 구분해 `/proc/<PID>/exe` 확인; 수정본의 `--install-containerd-proxy --check` 통과 후 중단된 단계 재실행 |
| CRI pull의 redirect 요청이 `Forbidden`/`403` | Squid 또는 상위 경로의 차단 가능성 | [지역별 registry redirect 진단](#cri-pull이-지역별-registry-redirect에서-차단될-때) |
| `--discover-registry-egress`가 오래 걸림 | 마지막 진행 단계의 연결 지연 가능성 | 기본 탐지는 90초 제한. 조회 호스트·단계를 확인하고 필요 시 `--timeout` 조정; 기본 탐지는 `Ctrl+C`로 중단 가능 |
| `ctr: content digest sha256:<DIGEST>: not found` | archive manifest가 참조한 config/layer blob 누락 | 손상 archive 반복 import를 중단하고 위 `--sync-images --image-list platform/monitoring/images.txt`로 새 pull/export부터 재실행 |
| `timed out waiting for ... externalsecrets` | ExternalSecret `Ready=True` 실패; OpenBao sealed/Store 503 가능 | 9단계의 `--unseal-openbao` plan과 [복구 Runbook](recovery.md#7-openbao-sealexternalsecret-timeout-복구) |
| TLS 준비 단계에서 종료 | 정상 staged install | 8단계 |
| Challenge 실패 | DNS-01/RFC2136 문제 | [DNS-01](letsencrypt-dns01.md) |
| `error checking oidc discovery URL` | API 호출 전 preflight가 잡아야 할 DNS/TLS/Gateway/issuer 문제 | `--configure-openbao-oidc` plan과 [OIDC 복구](recovery.md#9-openbao-oidc-discovery-오류-복구) |
| 공개 URL 연결 실패 | NAT/direct/Gateway/NIC 문제 | [네트워크](network-egress.md) |
