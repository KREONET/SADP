#!/usr/bin/env python3
"""질문과 답변으로 non-secret site.env를 만들고 기존 통합 설치기를 호출한다."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import ipaddress
import json
import os
import pathlib
import re
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cache


ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_TEMPLATE = ROOT / "environments" / "site.env.example"
DEFAULT_OUTPUT = pathlib.Path("/etc/sadp/site.env")
DRAFT_HEADER = "# SADP wizard draft: 검증 전 답변. configure-site에 직접 넘기지 마라"
DRAFT_BASE_PREFIX = "# sadp-draft-base-sha256="
DRAFT_BASE = re.compile(re.escape(DRAFT_HEADER + "\n" + DRAFT_BASE_PREFIX) + r"(none|[a-f0-9]{64})(?:\n|$)")
TLS_PROGRESS_KEYS = {"ACME_STAGING_VERIFIED", "TLS_ISSUER_MODE", "EXISTING_GATEWAY_TLS_READY"}
REPAIR_NEXT = "[NEXT] 같은 --repair 명령을 다시 실행하십시오"
ASSIGNMENT = re.compile(r"^(?P<key>[A-Z][A-Z0-9_]*)=(?P<value>.*)$")


@dataclass(frozen=True)
class Question:
    key: str
    label: str
    choices: tuple[str, ...] = ()
    optional: bool = False


SECTIONS: tuple[tuple[str, tuple[Question, ...]], ...] = (
    (
        "사이트 이름과 기본 서비스",
        (
            Question("SITE_NAME", "사이트 이름"),
            Question("APP_ENVIRONMENT", "앱 환경 이름"),
            Question("CLUSTER_NAME", "클러스터 이름"),
            Question("BASE_DOMAIN", "기본 도메인"),
            Question("APP_PROJECT", "기본 앱 프로젝트"),
            Question("STORAGE_CLASS", "기본 StorageClass"),
        ),
    ),
    (
        "GitOps와 이미지 저장소",
        (
            Question("FORGEJO_REPO_URL", "Forgejo SADP 저장소 HTTPS URL"),
            Question("FORGEJO_REVISION", "배포할 Git branch 또는 revision"),
            Question("OCI_REGISTRY", "컨테이너 이미지 저장소 host (OCI Registry, 로그인 IdP와 별개)"),
            Question("OCI_PROJECT", "OCI Registry project"),
            Question("TEST_APP_IMAGE_TAG", "테스트 앱 immutable image tag"),
            Question("PORTAL_IMAGE_TAG", "Portal immutable image tag"),
        ),
    ),
    (
        "RKE2 노드와 내부망",
        (
            Question("CLUSTER_MODE", "노드 구성", ("single", "multi")),
            Question("CONTROL_PLANE_HOSTNAME", "control-plane hostname"),
            Question("CONTROL_PLANE_IP", "control-plane 내부 IPv4"),
            Question("WORKER_NODES", "worker 목록(host=IPv4,host=IPv4)"),
            Question("INTERNAL_INTERFACE", "모든 노드의 내부 NIC 이름"),
            Question("EXTERNAL_INTERFACE", "외부 NIC 이름 (control-plane 필수)"),
            Question("WORKER_INTERNAL_ONLY", "worker가 외부 NIC 없는 내부망 전용인지", ("true", "false")),
            Question("GUARDED_INTERFACES", "추가 보호 NIC 목록(CSV, 없으면 -)", optional=True),
            Question("NODE_INTERNAL_CIDRS", "노드 내부 CIDR 목록"),
            Question("POD_CIDRS", "Pod CIDR 목록"),
            Question("SERVICE_CIDRS", "Service CIDR 목록"),
            Question("CLUSTER_DNS_IP", "Cluster DNS Service IP"),
            Question("CLUSTER_UPSTREAM_DNS", "CoreDNS upstream IPv4:port", optional=True),
            Question("KUBERNETES_API_ADDRESSES", "Kubernetes API 허용 주소 목록"),
            Question("RKE2_SERVER_ENDPOINT", "RKE2 server endpoint IPv4"),
        ),
    ),
    (
        "공개 경로와 Squid",
        (
            Question("PUBLIC_IP", "서비스 공인 IPv4"),
            Question("PUBLIC_EXPOSURE_MODE", "공개 방식", ("nat", "direct")),
            Question("PUBLIC_IP_NODE", "공인 IP 보유 Kubernetes Node 이름"),
            Question("GATEWAY_VIP", "MetalLB Gateway VIP"),
            Question("GATEWAY_ADDRESS_POOL", "MetalLB 주소 pool"),
            Question("SQUID_INTERNAL_IP", "Squid 담당 노드 내부 IPv4"),
            Question("SQUID_CLIENT_CIDRS", "Squid client CIDR 목록"),
            Question("EXTRA_PACKAGE_DOMAINS", "추가 허용 package domain(CSV, 없으면 -)", optional=True),
            Question("IDP_RELAY_ENABLED", "Envoy Gateway·Portal용 외부 IdP SNI relay 사용", ("true", "false")),
        ),
    ),
    (
        "인증과 TLS",
        (
            Question("IDENTITY_SOURCE_PROTOCOL", "외부 인증 원본 방식", ("openid", "saml")),
            Question("OIDC_ISSUER", "SADP가 사용할 OIDC issuer"),
            Question("OIDC_AUTHORIZATION_ENDPOINT", "OIDC authorization endpoint"),
            Question("OIDC_TOKEN_ENDPOINT", "OIDC token endpoint"),
            Question("OIDC_JWKS_URI", "OIDC JWKS URI"),
            Question("OIDC_END_SESSION_ENDPOINT", "OIDC logout endpoint(없으면 -)", optional=True),
            Question("OIDC_GROUPS_CLAIM", "OIDC 그룹 claim"),
            Question("OIDC_CLIENT_ID_CLAIM", "OIDC client ID claim"),
            Question("OIDC_SHARED_CLIENT_ID", "Provider 하나를 공유할 Client ID (앱별 Provider 사용은 -)", optional=True),
            Question("PORTAL_OIDC_CLIENT_ID", "Portal OIDC client ID"),
            Question("TLS_SOURCE", "TLS 인증서 방식", ("acme", "provided")),
            Question("ACME_EMAIL", "ACME 알림 email"),
            Question("DNS01_MODE", "DNS-01 방식", ("direct-rfc2136", "delegated-rfc2136")),
            Question("ACME_DELEGATION_TYPE", "DNS 위임 형식", ("cname", "ns")),
            Question("ACME_DELEGATED_ZONE", "위임받은 DNS zone"),
            Question("RFC2136_NAMESERVER", "RFC2136 nameserver IPv4:port"),
            Question("RFC2136_TSIG_KEY_NAME", "RFC2136 TSIG key 이름"),
            Question("DNS_RECURSIVE_NAMESERVERS", "DNS-01 self-check resolver 목록"),
            Question("PROVIDED_CERTIFICATE_PATH", "제공 인증서 경로 (.pem 절대경로 또는 wildcard/ 아래 상대경로)"),
            Question("PROVIDED_PRIVATE_KEY_PATH", "제공 개인키 경로 (.pem 절대경로 또는 wildcard/ 아래 상대경로)"),
        ),
    ),
    (
        "통합 설치 선택",
        (
            Question("SADP_INSTALL_GITOPS", "Argo GitOps를 구성할지", ("true", "false")),
            Question("SADP_ARGO_REPO_USERNAME", "Argo 저장소·Git push 인증 사용자명"),
            Question("SADP_ARGO_REPO_TOKEN_FILE", "Argo read token 파일 경로"),
            Question("SADP_GIT_PUSH_TOKEN_FILE", "Git push token 파일 경로(credential helper 사용은 -)", optional=True),
            Question("SADP_SSH_USER", "worker SSH 사용자(비밀번호 없는 sudo 필요)"),
            Question("SADP_DNS_TSIG_SECRET_FILE", "RFC2136 TSIG 파일 경로"),
            Question("SADP_INSTALL_MONITORING", "Prometheus/Loki/Alloy를 설치할지", ("true", "false")),
            Question("SADP_BUILD_IMAGES", "SADP 이미지를 빌드할지", ("true", "false")),
            Question("SADP_PREBUILT_BUNDLE", "사전 빌드 bundle 경로(기존 이미지 사용은 -)", optional=True),
            Question("SADP_BUILD_NODE", "빌드 worker 이름(자동 선택은 -)", optional=True),
            Question("SADP_DEPLOY_APPS", "기본 앱을 배포할지", ("true", "false")),
            Question("SADP_PORTAL_FORGEJO_TOKEN_FILE", "Portal 봇 Forgejo token 파일 경로"),
            Question("SADP_REGISTRY_PULL_DOCKERCONFIG", "Registry pull dockerconfig 경로"),
            Question("SADP_REGISTRY_PUSH_DOCKERCONFIG", "Registry push dockerconfig 경로"),
            Question("SADP_RUN_VERIFY", "설치 뒤 acceptance를 실행할지", ("true", "false")),
        ),
    ),
)


# 사이트의 인증 경계·이미지 식별자는 기본값이라는 이유로 생략하지 않는다.
QUICK_DEFAULTS = frozenset({
    "SITE_NAME", "APP_ENVIRONMENT", "CLUSTER_NAME", "APP_PROJECT", "STORAGE_CLASS",
    "FORGEJO_REVISION", "OIDC_GROUPS_CLAIM", "OIDC_CLIENT_ID_CLAIM",
    "SADP_INSTALL_GITOPS", "SADP_INSTALL_MONITORING", "SADP_BUILD_IMAGES",
    "SADP_BUILD_NODE", "SADP_DEPLOY_APPS", "SADP_RUN_VERIFY", "SADP_SSH_USER",
})


NETWORK_DEFAULTS = frozenset({
    "CONTROL_PLANE_IP", "NODE_INTERNAL_CIDRS", "POD_CIDRS", "SERVICE_CIDRS",
    "CLUSTER_DNS_IP", "CLUSTER_UPSTREAM_DNS", "KUBERNETES_API_ADDRESSES",
    "RKE2_SERVER_ENDPOINT", "GATEWAY_VIP", "GATEWAY_ADDRESS_POOL",
    "SQUID_INTERNAL_IP", "SQUID_CLIENT_CIDRS",
})


def network_default_questions(questions: tuple[Question, ...], values: dict[str, str]) -> list[Question]:
    return [q for q in questions if q.key in NETWORK_DEFAULTS and should_ask(q, values)
            and (values.get(q.key) or q.optional)]


def default_questions(questions: tuple[Question, ...], values: dict[str, str]) -> list[Question]:
    return [q for q in questions if q.key in QUICK_DEFAULTS and should_ask(q, values)
            and (values.get(q.key) or q.optional)
            and (not q.choices or values.get(q.key) in q.choices)]


def confirm(prompt: str, default: bool = False) -> bool:
    while True:
        raw = input(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        if not raw:
            return default
        if raw in {"y", "yes", "n", "no"}:
            return raw in {"y", "yes"}
        print("  y 또는 n을 입력하십시오.")


def local_interfaces() -> list[dict]:
    # 로컬 주소만 읽는다. NIC의 역할이나 원격 worker 구성을 default route로 추측하지 않는다.
    try:
        result = subprocess.run(["ip", "-j", "address", "show"], capture_output=True,
                                text=True, timeout=5, check=False)
        data = json.loads(result.stdout) if result.returncode == 0 else []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)
                and isinstance(item.get("ifname"), str) and item["ifname"] != "lo"]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def interface_ipv4(interface: dict) -> list[str]:
    addresses = []
    for info in interface.get("addr_info", []):
        if info.get("family") != "inet" or info.get("scope") != "global":
            continue
        try:
            address = ipaddress.IPv4Interface(f"{info['local']}/{info['prefixlen']}")
        except (KeyError, ValueError):
            continue
        if not address.ip.is_loopback and not address.ip.is_link_local:
            addresses.append(str(address))
    return addresses


def choose(prompt: str, options: list[str]) -> str | None:
    if not options:
        return None
    for index, option in enumerate(options, 1):
        print(f"  {index}. {option}")
    while True:
        raw = input(f"{prompt} (번호, Enter: 수동 입력): ").strip()
        if not raw:
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1]
        print("  목록의 번호를 입력하십시오.")


def suggest_network(values: dict[str, str]) -> set[str]:
    interfaces = local_interfaces()
    internal = {item["ifname"]: interface_ipv4(item) for item in interfaces if interface_ipv4(item)}
    if not internal:
        print("  로컬 IPv4 정보를 읽지 못했습니다. 네트워크 값을 직접 입력합니다.")
        return set()
    print("  현재 호스트의 NIC·IPv4 후보입니다. worker와 공인 NAT/VIP는 자동 판정하지 않습니다.")
    labels = {f"{name}: {', '.join(addresses)}": name for name, addresses in internal.items()}
    selected = choose("이 호스트가 control-plane이면 내부 NIC 선택", list(labels))
    if selected is None:
        return set()
    name = labels[selected]
    addresses = internal[name]
    address = addresses[0] if len(addresses) == 1 else choose("내부 IPv4 선택", addresses)
    if address is None:
        return set()
    external = choose("모든 노드에서 사용할 외부 NIC 선택",
                      [item["ifname"] for item in interfaces if item["ifname"] != name])
    candidate = {
        "CONTROL_PLANE_HOSTNAME": socket.gethostname().split(".")[0],
        "CONTROL_PLANE_IP": str(ipaddress.IPv4Interface(address).ip),
        "INTERNAL_INTERFACE": name,
        "NODE_INTERNAL_CIDRS": str(ipaddress.IPv4Interface(address).network),
    }
    if external:
        candidate["EXTERNAL_INTERFACE"] = external
    print("  제안값 (hostname은 Kubernetes Node 이름, CIDR은 전체 노드 내부망과 일치해야 합니다):")
    for key, value in candidate.items():
        print(f"    {key}={value}")
    print("  NIC 이름은 모든 노드에서 같아야 합니다. 추가 보호 NIC는 별도로 질문합니다.")
    if not confirm("이 값으로 해당 질문을 건너뛸까요?"):
        return set()
    values.update(candidate)
    return set(candidate)


def read_cluster(*arguments: str) -> dict:
    # 사용자 셸의 다른 kubeconfig(KUBECONFIG)를 따라가면 엉뚱한 클러스터의 주소를 저장할 수 있다.
    # 그래서 RKE2 고정 경로만 쓰고, 덮어쓰기는 전용 변수로만 받는다. 회귀 시험은 이 변수로 조회를
    # 끄거나 가짜 클러스터를 넣어, 시험을 돌린 호스트가 RKE2 노드인지에 결과가 흔들리지 않게 한다.
    kubectl = pathlib.Path(os.environ.get("SADP_WIZARD_KUBECTL") or "/var/lib/rancher/rke2/bin/kubectl")
    kubeconfig = pathlib.Path(os.environ.get("SADP_WIZARD_KUBECONFIG") or "/etc/rancher/rke2/rke2.yaml")
    if not kubectl.is_file() or not kubeconfig.is_file():
        return {}
    try:
        result = subprocess.run(
            [str(kubectl), "--kubeconfig", str(kubeconfig), "--request-timeout=3s",
             "get", *arguments, "-o", "json"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        data = json.loads(result.stdout) if result.returncode == 0 else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        # API 오류 원문에는 접속 정보가 섞일 수 있으므로 수동 입력 안내만 출력한다.
        return {}


def ipv4_list(raw: list[str], *, networks: bool = False) -> str | None:
    try:
        parsed = [ipaddress.ip_network(value, strict=True) if networks
                  else ipaddress.ip_address(value) for value in raw]
    except (ValueError, TypeError):
        return None
    if not parsed or any(value.version != 4 for value in parsed):
        return None
    return ",".join(dict.fromkeys(str(value) for value in parsed))


def pod_flag(pods: list[dict], node: str, container_name: str, flag: str) -> str | None:
    found = set()
    for pod in pods:
        spec = pod.get("spec", {})
        if spec.get("nodeName") != node:
            continue
        if pod.get("status", {}).get("phase") != "Running" or pod.get("metadata", {}).get("deletionTimestamp"):
            continue
        for container in spec.get("containers", []):
            if container.get("name") != container_name:
                continue
            command = container.get("command", []) + container.get("args", [])
            for index, argument in enumerate(command):
                if argument.startswith(flag + "="):
                    found.add(argument.split("=", 1)[1])
                elif argument == flag and index + 1 < len(command):
                    found.add(command[index + 1])
    # 생략된 실행 인자의 기본값이나 Node별 /24로 클러스터 전체 CIDR을 추측하지 않는다.
    return found.pop() if len(found) == 1 else None


def coredns_upstream(corefile: str, internal_cidrs: str) -> str | None:
    # 여러 zone·import·복수 upstream을 단일 endpoint 계약으로 축약하면 DNS 의미가 달라진다.
    lines = [line.split("#", 1)[0].strip() for line in corefile.splitlines()]
    lines = [line for line in lines if line]
    if not lines or not re.fullmatch(r"\.(?::53)?\s*\{", lines[0]):
        return None
    depth = 0
    targets = []
    for index, line in enumerate(lines):
        if re.match(r"(?:import|proxy)\b", line):
            return None
        if line.startswith("forward "):
            parts = line.removesuffix("{").split()
            if depth != 1 or len(parts) != 3 or parts[:2] != ["forward", "."]:
                return None
            targets.append(parts[2])
        depth += line.count("{") - line.count("}")
        if depth < 0 or (depth == 0 and index != len(lines) - 1):
            return None
    if depth or len(targets) != 1:
        return None
    host, separator, port = targets[0].partition(":")
    if not separator:
        port = "53"
    try:
        address = ipaddress.IPv4Address(host)
        networks = [ipaddress.IPv4Network(item) for item in internal_cidrs.split(",")]
        if not 1 <= int(port) <= 65535 or address.is_loopback or address.is_link_local:
            return None
        if not any(address in network for network in networks):
            return None
    except ValueError:
        return None
    return f"{address}:{int(port)}"


def guarded_candidates(values: dict[str, str], interfaces: list[dict]) -> str | None:
    existing = [name for name in values.get("GUARDED_INTERFACES", "").split(",") if name]
    roles = {values.get("INTERNAL_INTERFACE"), values.get("EXTERNAL_INTERFACE")}
    if roles.intersection(existing):
        return None
    candidates = []
    for interface in interfaces:
        name = interface["ifname"]
        # CNI·컨테이너 링크는 호스트의 예비 NIC 역할로 분류하지 않는다. VLAN·bond는 허용한다.
        if name in roles or re.match(r"^(?:cali|veth|flannel|cni|docker|kube-ipvs)", name):
            continue
        for info in interface.get("addr_info", []):
            try:
                address = ipaddress.ip_address(info.get("local", ""))
            except ValueError:
                continue
            if address.is_global and not address.is_multicast:
                candidates.append(name)
                break
    # 새 후보가 없어도 기존 보호 목록을 지우지 않는다. worker의 NIC는 로컬 탐지로 검증할 수 없다.
    return ",".join(dict.fromkeys(existing + candidates)) if candidates else None


def cluster_network_candidates(values: dict[str, str], nodes: list[dict] | None = None) -> dict[str, tuple[str, str]]:
    candidates: dict[str, tuple[str, str]] = {}
    if nodes is None:
        nodes = read_cluster("nodes").get("items", [])
    control_nodes = [node for node in nodes if any(
        role in node.get("metadata", {}).get("labels", {}) for role in
        ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master"))]
    node_name = values.get("CONTROL_PLANE_HOSTNAME")
    control_ip = values.get("CONTROL_PLANE_IP")
    if len(control_nodes) != 1 or control_nodes[0].get("metadata", {}).get("name") != node_name:
        return candidates
    internal_ips = [a.get("address") for a in control_nodes[0].get("status", {}).get("addresses", [])
                    if a.get("type") == "InternalIP"]
    if control_ip not in internal_ips or not ipv4_list([control_ip]):
        return candidates
    candidates["RKE2_SERVER_ENDPOINT"] = (control_ip, "선택한 단일 control-plane Node의 InternalIP")
    pods = read_cluster("pods", "-n", "kube-system").get("items", [])
    for key, container, flag in (
        ("POD_CIDRS", "kube-controller-manager", "--cluster-cidr"),
        ("SERVICE_CIDRS", "kube-apiserver", "--service-cluster-ip-range"),
    ):
        raw = pod_flag(pods, node_name, container, flag)
        parsed = ipv4_list(raw.split(","), networks=True) if raw else None
        if parsed:
            candidates[key] = (parsed, f"실행 중 {container}의 {flag}")
    dns_services = read_cluster("services", "-n", "kube-system", "-l", "k8s-app=kube-dns").get("items", [])
    dns_ips = {service.get("spec", {}).get("clusterIP") for service in dns_services}
    if len(dns_ips) == 1:
        dns_ip = ipv4_list(list(dns_ips))
        if dns_ip:
            candidates["CLUSTER_DNS_IP"] = (dns_ip, "실제 kube-dns Service clusterIP")
    service = read_cluster("service", "kubernetes", "-n", "default")
    slices = read_cluster("endpointslices", "-n", "default", "-l", "kubernetes.io/service-name=kubernetes")
    api_ips = [service.get("spec", {}).get("clusterIP")]
    for item in slices.get("items", []):
        for endpoint in item.get("endpoints", []):
            api_ips.extend(endpoint.get("addresses", []))
    parsed = ipv4_list(api_ips)
    if parsed and control_ip in api_ips:
        candidates["KUBERNETES_API_ADDRESSES"] = (parsed, "kubernetes Service와 EndpointSlice 실제 주소")
    configmaps = set()
    for pod in pods:
        if pod.get("metadata", {}).get("labels", {}).get("k8s-app") != "kube-dns":
            continue
        if pod.get("status", {}).get("phase") != "Running":
            continue
        for volume in pod.get("spec", {}).get("volumes", []):
            name = volume.get("configMap", {}).get("name")
            if name:
                configmaps.add(name)
    upstreams = set()
    for name in sorted(configmaps):
        cm = read_cluster("configmap", name, "-n", "kube-system")
        corefile = cm.get("data", {}).get("Corefile")
        if corefile is not None:
            upstreams.add(coredns_upstream(corefile, values.get("NODE_INTERNAL_CIDRS", "")))
    if len(upstreams) == 1 and None not in upstreams:
        candidates["CLUSTER_UPSTREAM_DNS"] = (upstreams.pop(), "CoreDNS Pod이 참조하는 Corefile의 forward")
    return candidates


def suggest_cluster_network(values: dict[str, str]) -> set[str]:
    print("  기존 RKE2 클러스터의 실행 인자·Service·DNS 설정을 읽고 있습니다.")
    candidates = cluster_network_candidates(values)
    interfaces = local_interfaces()
    local_ips = {str(ipaddress.IPv4Interface(address).ip) for item in interfaces
                 for address in interface_ipv4(item)}
    guarded = (guarded_candidates(values, interfaces)
               if values.get("CONTROL_PLANE_IP") in local_ips else None)
    if guarded:
        candidates["GUARDED_INTERFACES"] = (guarded, "기존 보호 목록 + 로컬 공인 IPv4/IPv6 NIC 후보")
    if not candidates:
        print("  확인 가능한 값이 없습니다. 예제 기본값을 실제 구성과 비교해 직접 입력하십시오.")
        return set()
    print("  확인된 값만 제안합니다. 조회되지 않은 값은 계속 직접 질문합니다:")
    for key, (value, source) in candidates.items():
        print(f"    {key}={value} ({source})")
        if values.get(key) != value:
            print(f"      기존/기본값: {values.get(key) or '비움'}")
    print("  DNS resolver 파일·복수 upstream은 자동 축약하지 않습니다.")
    if guarded:
        print("  보호 NIC 후보의 역할과 worker별 NIC를 확인하십시오. 기존 보호 목록은 유지했습니다.")
    if not confirm("위 값을 사용하고 해당 질문을 건너뛸까요?"):
        return set()
    values.update({key: value for key, (value, _) in candidates.items()})
    return set(candidates)


def automatic_network_defaults(values: dict[str, str]) -> dict[str, tuple[str, str]]:
    nodes = read_cluster("nodes").get("items", [])
    controls = [node for node in nodes if any(role in node.get("metadata", {}).get("labels", {})
                for role in ("node-role.kubernetes.io/control-plane", "node-role.kubernetes.io/master"))]
    if len(controls) != 1:
        return {}
    control = controls[0]
    ips = [item.get("address") for item in control.get("status", {}).get("addresses", [])
           if item.get("type") == "InternalIP" and ipv4_list([item.get("address")])]
    if len(ips) != 1:
        return {}
    interfaces = local_interfaces()
    matches = [(item["ifname"], ipaddress.IPv4Interface(address))
               for item in interfaces for address in interface_ipv4(item)
               if str(ipaddress.IPv4Interface(address).ip) == ips[0]]
    # default route나 사설 IP 여부로 내부 NIC를 추측하지 않고 실제 Node identity와 대조한다.
    if len(matches) != 1 or not control.get("metadata", {}).get("name"):
        return {}
    interface, address = matches[0]
    candidates = {
        "CONTROL_PLANE_HOSTNAME": (control["metadata"]["name"], "실제 control-plane Node 이름"),
        "CONTROL_PLANE_IP": (ips[0], "Node InternalIP와 로컬 NIC 일치"),
        "INTERNAL_INTERFACE": (interface, "Node InternalIP를 가진 로컬 NIC"),
        "NODE_INTERNAL_CIDRS": (str(address.network), "로컬 내부 NIC의 prefix·worker의 별도 대역은 확인 필요"),
    }
    probe = dict(values, **{key: value for key, (value, _) in candidates.items()})
    candidates.update(cluster_network_candidates(probe, nodes))
    return candidates


def collect_answers(values: dict[str, str], *, advanced: bool, detect: bool,
                    draft_for: pathlib.Path | None = None) -> None:
    template_values = parse_values(DEFAULT_TEMPLATE.read_text(encoding="utf-8"))
    for title, questions in SECTIONS:
        print(f"\n== {title} ==")
        skipped: set[str] = set()
        keep_network = False
        automatic = {}
        if detect and not advanced and any(q.key == "INTERNAL_INTERFACE" for q in questions):
            print("  기본값을 표시하기 전에 현재 RKE2·로컬 NIC 정보를 조회합니다.")
            automatic = automatic_network_defaults(values)
        proposed = dict(values, **{key: value for key, (value, _) in automatic.items()})
        network_defaults = network_default_questions(questions, proposed) if not advanced else []
        if network_defaults:
            print("  IP·CIDR 제안값 (확인된 실제 값 우선, 나머지는 출처 표시):")
            displayed = [q for q in questions if q in network_defaults or q.key in automatic]
            for question in displayed:
                value = proposed.get(question.key, "")
                source = (automatic[question.key][1] if question.key in automatic else
                          "예제와 동일·미확인" if value == template_values.get(question.key) else "기존값·미확인")
                print(f"    {question.label}: {value or '비움'} [{source}]")
                if question.key in automatic and values.get(question.key) != value:
                    print(f"      기존/예제값: {values.get(question.key) or '비움'}")
            keep_network = confirm("IP·CIDR은 위 제안값을 사용하고 질문을 생략할까요?", default=True)
            if keep_network:
                values.update({key: value for key, (value, _) in automatic.items()})
                skipped.update(q.key for q in network_defaults)
                skipped.update(automatic)
            print("  미확인 노드·NIC 역할과 추가 보호 NIC·공인 IP·공개 방식은 별도로 확인합니다.")
        defaults = default_questions(questions, values) if not advanced else []
        if len(defaults) > 1:
            print("  다음 기본/기존 설정은 한 번에 유지할 수 있습니다:")
            for question in defaults:
                print(f"    {question.label}: {values.get(question.key) or '자동 선택'}")
            if confirm("위 설정을 유지하고 개별 질문을 생략할까요?", default=True):
                skipped.update(q.key for q in defaults)
        if detect and not keep_network and not automatic and any(q.key == "INTERNAL_INTERFACE" for q in questions):
            skipped.update(suggest_network(values))
        for question in questions:
            if detect and not keep_network and question.key == "GUARDED_INTERFACES":
                skipped.update(suggest_cluster_network(values))
            if question.key not in skipped and should_ask(question, values):
                propose_topology_default(question, values)
                values[question.key] = answer(question, values.get(question.key, ""))
        if draft_for is not None:
            save_draft(draft_for, values)


def parse_values(content: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in content.splitlines():
        match = ASSIGNMENT.match(line)
        if match:
            values[match.group("key")] = match.group("value")
    return values


def replace_values(content: str, updates: dict[str, str]) -> str:
    found: set[str] = set()
    rendered: list[str] = []
    for line in content.splitlines():
        match = ASSIGNMENT.match(line)
        if match and match.group("key") in updates:
            key = match.group("key")
            rendered.append(f"{key}={updates[key]}")
            found.add(key)
        else:
            rendered.append(line)
    missing = sorted(set(updates) - found)
    # 이전 env에 없던 질문 항목도 저장해야 설치 필수 입력이 조용히 누락되지 않는다.
    known = {question.key for _, questions in SECTIONS for question in questions}
    known.update(parse_values(DEFAULT_TEMPLATE.read_text(encoding="utf-8")))
    if set(missing) - known:
        raise ValueError("template에 없는 key: " + ", ".join(missing))
    rendered.extend(f"{key}={updates[key]}" for key in missing)
    return "\n".join(rendered) + "\n"


def answer(question: Question, current: str) -> str:
    while True:
        choices = f" ({'/'.join(question.choices)})" if question.choices else ""
        default = current if current else "비움"
        raw = input(f"{question.label}{choices} [{default}]: ").strip()
        value = current if not raw else ("" if raw == "-" else raw)
        if not value and not question.optional:
            print("  값이 필요합니다.", file=sys.stderr)
            continue
        if question.choices and value not in question.choices:
            print("  허용 값: " + ", ".join(question.choices), file=sys.stderr)
            continue
        return value


def should_ask(question: Question, values: dict[str, str]) -> bool:
    if question.key == "PORTAL_OIDC_CLIENT_ID":
        return not values.get("OIDC_SHARED_CLIENT_ID")
    if question.key == "WORKER_NODES":
        return values.get("CLUSTER_MODE", "multi") != "single"
    if question.key == "WORKER_INTERNAL_ONLY":
        return values.get("CLUSTER_MODE", "multi") != "single"
    if question.key == "SADP_SSH_USER":
        return values.get("CLUSTER_MODE", "multi") != "single"
    if question.key == "PUBLIC_IP_NODE":
        return values.get("PUBLIC_EXPOSURE_MODE") == "direct"
    if question.key.startswith("RFC2136_") or question.key in {
        "ACME_EMAIL",
        "DNS01_MODE",
        "DNS_RECURSIVE_NAMESERVERS",
        "SADP_DNS_TSIG_SECRET_FILE",
    }:
        return values.get("TLS_SOURCE") == "acme"
    if question.key in {"ACME_DELEGATION_TYPE", "ACME_DELEGATED_ZONE"}:
        return values.get("TLS_SOURCE") == "acme" and values.get("DNS01_MODE") == "delegated-rfc2136"
    if question.key in {"PROVIDED_CERTIFICATE_PATH", "PROVIDED_PRIVATE_KEY_PATH"}:
        return values.get("TLS_SOURCE") == "provided"
    if question.key == "SADP_ARGO_REPO_TOKEN_FILE":
        return values.get("SADP_INSTALL_GITOPS") == "true"
    if question.key == "SADP_PREBUILT_BUNDLE":
        return values.get("SADP_BUILD_IMAGES") != "true"
    if question.key == "SADP_BUILD_NODE":
        return values.get("SADP_BUILD_IMAGES") == "true"
    if question.key in {
        "SADP_REGISTRY_PULL_DOCKERCONFIG",
        "SADP_REGISTRY_PUSH_DOCKERCONFIG",
        "SADP_PORTAL_FORGEJO_TOKEN_FILE",
    }:
        return values.get("SADP_DEPLOY_APPS") == "true"
    return True


def clear_inactive(values: dict[str, str]) -> None:
    if values.get("CLUSTER_MODE") == "single":
        values["WORKER_NODES"] = ""
    if values.get("PUBLIC_EXPOSURE_MODE") != "direct":
        values["PUBLIC_IP_NODE"] = ""
    if values.get("TLS_SOURCE") == "acme":
        # 공통 계약 검증은 ACME에서도 PEM 경로를 요구하므로 사용하지 않는 기본 경로는 보존한다.
        if values.get("DNS01_MODE") != "delegated-rfc2136":
            values["ACME_DELEGATION_TYPE"] = ""
            values["ACME_DELEGATED_ZONE"] = ""
    else:
        values["SADP_DNS_TSIG_SECRET_FILE"] = ""
        # provided 모드는 운영 PEM을 이미 확보한 설치 방식이므로 HTTPS 준비 상태와 함께 기록한다.
        values["EXISTING_GATEWAY_TLS_READY"] = "true"
    if values.get("SADP_INSTALL_GITOPS") != "true":
        values["SADP_ARGO_REPO_TOKEN_FILE"] = ""
    if values.get("SADP_BUILD_IMAGES") == "true":
        values["SADP_PREBUILT_BUNDLE"] = ""
    if values.get("SADP_BUILD_IMAGES") != "true":
        values["SADP_BUILD_NODE"] = ""
    if values.get("SADP_DEPLOY_APPS") != "true":
        values["SADP_PORTAL_FORGEJO_TOKEN_FILE"] = ""
        values["SADP_REGISTRY_PULL_DOCKERCONFIG"] = ""
        values["SADP_REGISTRY_PUSH_DOCKERCONFIG"] = ""


class ValidationError(RuntimeError):
    """입력 검증 실패만 재질문하고 파일 접근·저장 오류는 기존처럼 중단한다."""


def validate(candidate: pathlib.Path) -> None:
    command = [
        sys.executable,
        str(ROOT / "scripts/site/configure-site.py"),
        "--env-file",
        str(candidate),
        "--check",
    ]
    result = subprocess.run(command, cwd=ROOT, check=False, capture_output=True, text=True)
    if result.returncode:
        raise ValidationError(result.stderr.strip() or "site.env 검증 실패")
    print(result.stdout, end="")


def repair_answers(message: str, values: dict[str, str]) -> bool:
    questions = {q.key: q for _, section in SECTIONS for q in section}
    known = set(parse_values(DEFAULT_TEMPLATE.read_text(encoding="utf-8"))) | set(questions)
    suggested = list(dict.fromkeys(key for key in re.findall(r"\b[A-Z][A-Z0-9_]+\b", message)
                                   if key in known))
    # 범위 오류는 CIDR뿐 아니라 노드 IP 오타일 수도 있으므로 어느 쪽을 고칠지 사용자가 고른다.
    if "outside NODE_INTERNAL_CIDRS" in message:
        related = "WORKER_NODES" if "worker " in message else "CONTROL_PLANE_IP"
        suggested = list(dict.fromkeys(suggested + [related]))
    if "CIDR" in message and "overlap" in message:
        suggested = list(dict.fromkeys(suggested + ["NODE_INTERNAL_CIDRS", "POD_CIDRS", "SERVICE_CIDRS"]))
    print("\n다른 답변은 유지합니다. 오류에 관련된 항목만 수정하십시오.")
    for index, key in enumerate(suggested, 1):
        label = questions[key].label if key in questions else key
        print(f"  {index}. {key}: {label} [{values.get(key) or '비움'}]")
    if "outside NODE_INTERNAL_CIDRS" in message:
        print("  노드 IP 오타 또는 내부망 CIDR 불일치입니다. 실제 NIC의 주소·prefix를 확인하십시오.")
        print("  CIDR을 수정하면 control-plane·worker·Squid 주소가 모두 포함되는지도 검증합니다.")
    while True:
        default = suggested[0] if suggested else "없음"
        raw = input(f"수정할 번호/key (쉼표로 여러 개, Enter: {default}, ?: 목록, q: 취소): ").strip()
        if raw.lower() == "q":
            return False
        if raw == "?":
            print("  " + ", ".join(sorted(known)))
            continue
        selections = [part.strip() for part in raw.split(",")] if raw else suggested[:1]
        keys = []
        for selection in selections:
            if selection.isdigit() and 1 <= int(selection) <= len(suggested):
                selection = suggested[int(selection) - 1]
            if selection not in known:
                break
            keys.append(selection)
        else:
            if keys:
                for key in dict.fromkeys(keys):
                    question = questions.get(key, Question(key, key, optional=True))
                    values[key] = answer(question, values.get(key, ""))
                clear_inactive(values)
                return True
        print("  표시된 번호 또는 유효한 설정 key를 입력하십시오.")


def save_with_repair(output: pathlib.Path, content: str, values: dict[str, str]) -> bool:
    while True:
        # 오류를 고치는 중에도 설치기가 읽는 기존 파일은 마지막 검증 성공본을 유지한다.
        try:
            write_candidate(output, replace_values(content, values))
            return True
        except ValidationError as error:
            print(str(error), file=sys.stderr)
            if not repair_answers(str(error), values):
                print("[INFO] 수정 취소: 기존 파일을 보존하고 설치하지 않습니다.")
                return False


def ensure_output_writable(output: pathlib.Path) -> None:
    parent = output.parent
    while not parent.exists() and not parent.is_symlink() and parent != parent.parent:
        parent = parent.parent
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise PermissionError(output)
    if output.is_symlink() or (output.exists() and not (output.is_file() and os.access(output, os.R_OK))):
        raise PermissionError(output)


def write_candidate(output: pathlib.Path, content: str, *, validate_env: bool = True) -> None:
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if output.is_symlink():
        raise RuntimeError(f"symlink 출력은 허용하지 않음: {output}")
    fd, raw_path = tempfile.mkstemp(prefix=".site.env.", dir=output.parent, text=True)
    candidate = pathlib.Path(raw_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(content)
        if validate_env:
            validate(candidate)
        os.replace(candidate, output)
    finally:
        candidate.unlink(missing_ok=True)


def draft_path(output: pathlib.Path) -> pathlib.Path:
    return output.with_name(output.name + ".draft")


@cache
def site_schema():
    # 검증 전 답변에도 site.env와 같은 Secret 판별 기준을 적용한다.
    spec = importlib.util.spec_from_file_location("configure_site", ROOT / "scripts/site/configure-site.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def draft_values(values: dict[str, str]) -> dict[str, str]:
    schema = site_schema()
    safe = {}
    for key, value in values.items():
        if key not in schema.KNOWN_KEYS:
            continue
        # 경로 질문에 붙여넣은 본문과 사용자 템플릿의 임의 key·주석은 초안에 옮기지 않는다.
        path = value.strip("\"'")
        if schema.SENSITIVE_VALUE.search(value) or re.search(r"://[^/\s?#]*@", value):
            continue
        if value and key.endswith(("_TOKEN_FILE", "_SECRET_FILE", "_DOCKERCONFIG")):
            try:
                schema.safe_absolute_path(path, key)
            except schema.ConfigError:
                continue
        elif value and key in {"PROVIDED_CERTIFICATE_PATH", "PROVIDED_PRIVATE_KEY_PATH"}:
            if not path.startswith(("/", "wildcard/")) or not path.lower().endswith(".pem"):
                continue
        safe[key] = value
    return safe


def read_regular_file(path: pathlib.Path) -> tuple[bytes, float]:
    # 기준선을 읽는 사이 링크나 FIFO로 바뀌어도 대상을 따라가거나 입력을 기다리지 않는다.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"일반 파일만 사용할 수 있음: {path}")
        return stream.read(), info.st_mtime


def output_sha256(output: pathlib.Path) -> str:
    try:
        data, _ = read_regular_file(output)
    except FileNotFoundError:
        return "none"
    return hashlib.sha256(data).hexdigest()


def save_draft(output: pathlib.Path, values: dict[str, str]) -> bool:
    path = draft_path(output)
    try:
        header = f"{DRAFT_HEADER}\n{DRAFT_BASE_PREFIX}{output_sha256(output)}"
        write_candidate(path, replace_values(header, draft_values(values)), validate_env=False)
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        print(f"[WARN] 답변 초안 저장 실패: {path} ({error})", file=sys.stderr)
        return False
    return True


class StaleDraftError(ValueError):
    """명시적인 이어하기에서 오래된 답변을 자동 적용하지 않도록 사용 오류로 구분한다."""


def read_draft(output: pathlib.Path, *, resume: bool, yes: bool) -> dict[str, str] | None:
    path = draft_path(output)
    try:
        data, mtime = read_regular_file(path)
    except FileNotFoundError:
        return None
    content = data.decode("utf-8")
    modified = datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    base = DRAFT_BASE.match(content)
    if base and base.group(1) == output_sha256(output):
        use = resume or yes or confirm(f"이전 중단된 답변 초안이 있습니다({modified}). 이어서 진행할까요?", default=True)
    elif resume:
        raise StaleDraftError(f"답변 초안 이후 site.env가 바뀌었습니다({modified})")
    elif yes:
        print(f"[WARN] site.env가 초안보다 새로워 초안을 적용하지 않음: {path}", file=sys.stderr)
        return None
    else:
        use = confirm(f"이전 답변 초안({modified}): site.env가 초안 이후 바뀌었습니다. "
                      "그래도 초안 답변을 적용할까요?", default=False)
    return draft_values(parse_values(content)) if use else None


def interruption_reason(error: BaseException) -> str:
    if isinstance(error, EOFError):
        return "입력 종료(EOF)"
    if isinstance(error, KeyboardInterrupt):
        return "사용자 중단(Ctrl+C)"
    return str(error)


def installer_command(args: argparse.Namespace, output: pathlib.Path) -> list[str]:
    command = [
        "bash",
        str(ROOT / "scripts/install/sadp-install.sh"),
        "--env-file",
        str(output),
        "--phase",
        args.phase,
    ]
    if args.node_name:
        command.extend(("--node-name", args.node_name))
    if args.allow_dirty:
        command.append("--allow-dirty")
    if args.skip_idp_verify:
        command.append("--skip-idp-verify")
    if args.resume:
        command.append("--resume")
    if args.apply:
        command.append("--apply")
    return command


def propose_topology_default(question: Question, values: dict[str, str]) -> None:
    """앞 답변으로 알 수 있는 네트워크 사실을 다음 질문의 기본값에 반영한다.

    worker가 내부망 전용이면 Envoy Gateway·Portal(HTTPS_PROXY를 쓰지 않음)이 외부 IdP에 닿을
    경로가 relay뿐이다. 사이트에서 이 조합을 false로 두어 SecurityPolicy가 거부된 일이 있었다.
    값은 바꾸지 않고 기본값만 제안하며 사용자가 그대로 확인하거나 바꾼다.
    """
    if (question.key == "IDP_RELAY_ENABLED" and values.get("WORKER_INTERNAL_ONLY") == "true"
            and values.get("IDP_RELAY_ENABLED", "false") != "true"):
        print("  worker가 내부망 전용이라 외부 IdP 경로는 relay뿐입니다. 기본값을 true로 제안합니다.")
        values["IDP_RELAY_ENABLED"] = "true"


def apply_defaults(values: dict[str, str]) -> None:
    """옛 template/site.env에 없는 선택 key의 기본값. 질문 전에 채워야 boolean 질문이 빈 값을 받지 않는다."""
    values.setdefault("CLUSTER_MODE", "multi")
    values.setdefault("SADP_SSH_USER", "root")
    values.setdefault("WORKER_INTERNAL_ONLY", "false")
    values.setdefault("IDP_RELAY_ENABLED", "false")
    values.setdefault("SADP_PORTAL_FORGEJO_TOKEN_FILE", "/etc/sadp/secrets/forgejo-portal-token")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="질문과 답변으로 site.env를 만들고 SADP 통합 설치 phase를 실행합니다."
    )
    parser.add_argument("--template", type=pathlib.Path, default=DEFAULT_TEMPLATE)
    parser.add_argument("--output", type=pathlib.Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--phase", choices=("none", "all", "render", "node", "cluster"), default="none"
    )
    parser.add_argument("--node-name")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--resume", action="store_true", help="all phase를 이어서 실행하도록 설치기로 전달")
    parser.add_argument("--yes", action="store_true", help="기준선이 같은 초안만 이어하기, 최종 저장 확인 생략")
    parser.add_argument("--resume-draft", action="store_true", help="site.env 기준선이 같은 답변 초안을 묻지 않고 사용")
    parser.add_argument("--show-questions", action="store_true")
    parser.add_argument("--advanced", action="store_true", help="기본값 생략 없이 기존 상세 질문 사용")
    parser.add_argument("--no-detect", action="store_true", help="로컬 NIC와 RKE2 클러스터 네트워크 조회 생략")
    parser.add_argument("--repair", action="store_true", help="기존 출력 env를 검증하고 오류 항목만 수정")
    parser.add_argument(
        "--skip-idp-verify", action="store_true", help="설치기로 전달: 외부 IdP discovery 대조 생략(폐쇄망)"
    )
    return parser.parse_args()


def confirm_save(args: argparse.Namespace, values: dict[str, str], *, drafts_enabled: bool) -> bool:
    print("SADP 대화형 설치 준비")
    print("- Enter: 현재값 유지, - 입력: 선택값 비우기")
    print("- password/token/private key 본문은 묻지 않고 root 전용 파일 경로만 받습니다.")
    if args.repair:
        print("- 오류 수정 모드: 기존 파일을 검증하고 오류 항목만 다시 묻습니다.")
    else:
        print("- 간편 모드: 기본 설정을 묶어 확인합니다. 모두 바꾸려면 --advanced를 사용합니다."
              if not args.advanced else "- 상세 모드: 모든 활성 항목을 개별 질문합니다.")
    if args.apply:
        print(f"- 저장 후 {args.phase} phase를 실제 적용합니다.")
        if args.phase == "all":
            print("- Git commit/push와 노드 순차 재시작에 따른 서비스 중단이 포함됩니다.")
    if not args.repair:
        collect_answers(values, advanced=args.advanced, detect=not (args.no_detect or args.advanced),
                        draft_for=args.output if drafts_enabled else None)
    clear_inactive(values)

    print("\n저장 전 요약")
    print(f"  site={values.get('SITE_NAME', '미입력')} cluster={values.get('CLUSTER_NAME', '미입력')}")
    print(f"  domain={values.get('BASE_DOMAIN', '미입력')} public={values.get('PUBLIC_EXPOSURE_MODE', '미입력')}")
    print(f"  control-plane={values.get('CONTROL_PLANE_HOSTNAME', '미입력')} workers={values.get('WORKER_NODES', '')}")
    print(f"  NIC: internal={values.get('INTERNAL_INTERFACE', '미입력')} external={values.get('EXTERNAL_INTERFACE', '미입력')}"
          f" guarded={values.get('GUARDED_INTERFACES') or '없음'}")
    print(f"  내부망 CIDR={values.get('NODE_INTERNAL_CIDRS', '미입력')} control-plane IP={values.get('CONTROL_PLANE_IP', '미입력')}")
    print(f"  output={args.output}")
    return args.yes or input("검증 후 저장할까요? [y/N]: ").strip().lower() in {"y", "yes"}


def main() -> int:
    args = parse_args()
    if args.repair and args.resume_draft:
        print("[FAIL] --repair는 저장된 site.env만 고칩니다. 답변 초안 이어하기(--resume-draft)와 함께 쓸 수 없습니다",
              file=sys.stderr)
        print("[NEXT] 초안을 이어가려면 --repair 없이 --resume-draft로 실행하고, "
              "저장된 site.env를 고치려면 --resume-draft 없이 --repair로 실행하십시오", file=sys.stderr)
        return 2
    if args.resume and args.phase != "all":
        print("[FAIL] --resume은 --phase all에서만 사용할 수 있습니다.", file=sys.stderr)
        print("[NEXT] bash ./sadp --install --interactive --phase all --resume", file=sys.stderr)
        return 2
    if args.apply and args.phase == "none":
        print("[FAIL] --apply에는 --phase가 필요함", file=sys.stderr)
        print("[NEXT] --phase all|render|node|cluster 중 하나와 함께 실행: "
              "bash ./sadp --install --interactive --env-file <site.env> --phase all --apply", file=sys.stderr)
        return 2
    if args.show_questions:
        for title, questions in SECTIONS:
            print(f"[{title}]")
            for question in questions:
                print(f"  {question.key}: {question.label}")
        return 0

    try:
        ensure_output_writable(args.output)
    except OSError:
        print(f"[FAIL] site.env 출력 경로에 쓸 수 없음: {args.output}", file=sys.stderr)
        print("[NEXT] sudo bash ./sadp --install --interactive          (기본 /etc/sadp/site.env)", file=sys.stderr)
        print("[NEXT] 또는 쓰기 가능한 경로 지정: bash ./sadp --install-wizard --output <경로>", file=sys.stderr)
        return 1
    if args.repair and not args.output.is_file():
        print("[FAIL] --repair에는 기존 --output 파일이 필요합니다.", file=sys.stderr)
        print("[NEXT] --repair 없이 같은 명령을 실행해 답변을 입력하거나 초안을 이어가십시오.", file=sys.stderr)
        return 1
    draft = draft_path(args.output)
    drafts_enabled = not args.repair and not args.output.resolve().is_relative_to(ROOT)
    if args.repair:
        if os.path.lexists(draft):
            print(f"[INFO] 답변 초안은 사용하지 않음(--repair): {draft}")
    elif not drafts_enabled:
        print("[WARN] 저장소 내부 출력은 답변 초안을 저장하지 않습니다.", file=sys.stderr)

    values = None
    try:
        previous = read_draft(args.output, resume=args.resume_draft, yes=args.yes) if drafts_enabled else None
        output_exists = args.output.exists()
        source = args.output if args.repair or output_exists else args.template
        if source.is_file() and not source.is_symlink():
            content = source.read_text(encoding="utf-8")
        elif previous is not None and not source.exists() and not source.is_symlink():
            # 외부 템플릿이 사라져도 초안에 담긴 설정으로 이어갈 수 있다.
            content = ""
        else:
            raise ValueError(f"입력 template/site.env를 읽을 수 없음: {source}")
        values = parse_values(content)
        if previous is not None:
            if output_exists:
                # 설치기가 전진시킨 TLS 단계는 현재 site.env에만 기록된다.
                for key in TLS_PROGRESS_KEYS:
                    previous.pop(key, None)
            values.update(previous)
        apply_defaults(values)
        confirmed = confirm_save(args, values, drafts_enabled=drafts_enabled)
        if not confirmed:
            print("[INFO] 저장하지 않고 종료")
        if not confirmed or not save_with_repair(args.output, content, values):
            if args.repair:
                print(REPAIR_NEXT, file=sys.stderr)
            elif drafts_enabled and save_draft(args.output, values):
                print(f"[INFO] 답변 초안 유지: {draft}")
            return 1 if confirmed else 0
    except StaleDraftError as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        print(f"[NEXT] 현재 site.env로 시작하려면 초안을 지운 뒤 다시 실행: rm {shlex.quote(str(draft.absolute()))}",
              file=sys.stderr)
        print("[NEXT] 초안 내용을 확인하려면 --resume-draft 없이 실행해 묻는 질문에 답하십시오", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError, ImportError, OSError, RuntimeError, ValueError) as error:
        print(f"[FAIL] 질문형 설치 중단: {interruption_reason(error)}", file=sys.stderr)
        if args.repair:
            print(REPAIR_NEXT, file=sys.stderr)
            return 1
        # 이어하기 여부를 묻는 동안 끊기면 기존 초안을 초기값으로 덮어쓰지 않는다.
        if values is not None:
            saved = drafts_enabled and save_draft(args.output, values)
        else:
            saved = isinstance(error, (EOFError, KeyboardInterrupt)) and drafts_enabled and draft.is_file()
        if saved:
            print(f"[NEXT] 답변 초안 저장: {draft}. 같은 명령으로 다시 실행하면 이어서 진행합니다", file=sys.stderr)
        else:
            print("[NEXT] 입력 파일과 출력 경로를 확인한 뒤 같은 명령을 다시 실행하십시오.", file=sys.stderr)
        return 1
    if drafts_enabled:
        try:
            draft.unlink(missing_ok=True)
        except OSError as error:
            print(f"[WARN] 검증된 env 저장 후 초안 삭제 실패: {draft} ({error})", file=sys.stderr)
    print(f"[OK]   검증된 site.env 저장(mode 0600): {args.output}")
    print("[INFO] 외부 IdP client Secret을 준비하십시오: "
          + ("공통 Secret 1개" if values.get("OIDC_SHARED_CLIENT_ID") else "secure-demo/portal/openbao 각각 1개"))
    print("[INFO] all --apply를 터미널에서 실행하면 없는 Secret만 숨김 입력받아 root 전용 파일로 저장합니다.")

    if args.phase == "none":
        print("다음 단계:")
        print(f"  bash ./sadp --install --env-file {args.output} --phase all")
        print(f"  bash ./sadp --install --env-file {args.output} --phase render --apply")
        return 0

    command = installer_command(args, args.output)
    print("[INFO] 기존 통합 설치기로 전달: " + " ".join(command))
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EOFError, KeyboardInterrupt, RuntimeError, OSError, ValueError) as error:
        print(f"\n[FAIL] 질문형 설치 중단: {interruption_reason(error)}", file=sys.stderr)
        print("[NEXT] 입력 파일과 출력 경로를 확인한 뒤 같은 명령을 다시 실행하십시오.", file=sys.stderr)
        raise SystemExit(1)
