#!/usr/bin/env python3
"""호스트를 바꾸지 않고 무인 설치의 중단·재시작·TLS 기록 경계를 검증한다."""
import importlib.util
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import os
import shlex
from pathlib import Path
import subprocess
import tempfile
import tarfile
import unittest
from unittest.mock import Mock, patch

import sadp_test_fixture

# 지문은 실제 렌더 결과로 검증하므로 사이트별 계약 대신 예제 입력으로 만든 사본을 사용한다.
sadp_test_fixture.reexec_in_fixture(__file__)

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("install_all", ROOT / "scripts/install/sadp-install-all.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
EXAMPLE = (ROOT / "environments/site.env.example").read_text()


class Simulation(mod.Installer):
    def __init__(self, path):
        super().__init__(path)
        self.node_name = self.cfg["nodes"]["controlHostname"]
        self.state = path.parent / "state"
        self.state.mkdir(exist_ok=True)
        self.events = []
        self.fail_phase = False
        self.fail_drain = False
        self.node_states = {}
        self.bad_certificate = False

    def node(self, name):
        control = self.cfg["nodes"]["controlHostname"]
        addresses = {control: self.cfg["nodes"]["controlIP"], **dict(self.cfg["nodes"]["workers"])}
        return self.node_states.setdefault(name, {
            "metadata": {"name": name, "annotations": {},
                         "labels": {"node-role.kubernetes.io/control-plane": ""} if name == control else {}},
            "spec": {"unschedulable": False, "taints": []},
            "status": {"conditions": [{"type": "Ready", "status": "True"}],
                       "addresses": [{"type": "InternalIP", "address": addresses.get(name)}]},
        })

    def kctl(self, *args, **kwargs):
        self.events.append(args)
        body = {}
        if args[0] == "drain":
            self.node(args[1])["spec"]["unschedulable"] = True
            if self.fail_drain:
                raise mod.InstallError("PDB rejected drain")
        elif args[0] == "uncordon":
            self.node(args[1])["spec"]["unschedulable"] = False
        elif args[:2] == ("annotate", "node"):
            annotations = self.node(args[2])["metadata"]["annotations"]
            if args[3].endswith("-"):
                del annotations[args[3][:-1]]
            else:
                key, value = args[3].split("=")
                annotations[key] = value
        elif args[:2] == ("get", "node"):
            body = self.node(args[2])
        elif args[:2] == ("get", "nodes"):
            names = [self.node_name, *dict(self.cfg["nodes"]["workers"])]
            body = {"items": [self.node(name) for name in names]}
        elif args[:2] == ("get", "certificate"):
            tls = self.cfg["tls"]
            suffix = "-staging" if tls["issuerMode"] == "staging" else ""
            body = {"metadata": {"generation": 2},
                    "spec": {"issuerRef": {"name": tls["clusterIssuerName"] + suffix}},
                    "status": {"conditions": [{"type": "Ready", "status": "True",
                                                "observedGeneration": 1 if self.bad_certificate else 2}]}}
        return subprocess.CompletedProcess(args, 0, json.dumps(body).encode())

    def phase(self, phase, **kwargs):
        self.events.append((phase, self.cfg["tls"]["issuerMode"], self.cfg["tls"]["existingReady"]))
        if self.fail_phase:
            raise mod.InstallError("platform unavailable")

    def publish(self):
        self.events.append(("publish", self.cfg["tls"]["issuerMode"], self.cfg["tls"]["existingReady"]))

    def wait_node(self, name):
        self.events.append(("ready", name))


class InstallAllTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = Path(self.temp.name) / "site.env"
        self.env.write_text(EXAMPLE)
        self.installer = Simulation(self.env)

    def test_service_failure_names_only_known_unit_and_action(self):
        for unit in ("rke2-server", "docker"):
            for arguments, action in ((["is-active", "--quiet", unit], "실행 상태 확인"),
                                      (["restart", unit], "재시작")):
                with self.subTest(unit=unit, action=action), patch.object(mod.subprocess, "Popen") as process:
                    process.return_value.communicate.return_value = (b"", b"private-response-fixture")
                    process.return_value.returncode = 4
                    with self.assertRaises(mod.InstallError) as caught:
                        self.installer.run(["systemctl", *arguments], capture=True)
                    message = str(caught.exception)
                    self.assertIn(unit + ".service " + action, message)
                    self.assertIn("systemctl show " + unit, "\n".join(caught.exception.next_steps))
                    self.assertNotIn("private-response-fixture", message)

    def test_other_failure_keeps_arguments_and_response_private(self):
        with patch.object(mod.subprocess, "Popen") as process:
            process.return_value.communicate.return_value = (b"", b"private-response-fixture")
            process.return_value.returncode = 1
            with self.assertRaises(mod.InstallError) as caught:
                self.installer.run(["git", "private-argument-fixture"], capture=True)
            self.assertNotIn("private-", str(caught.exception))

    def test_git_failure_classifies_without_echoing_credentials(self):
        fixtures = (
            ("could not read Username: terminal prompts disabled", "인증정보를 읽을 수 없음"),
            ("Authentication failed", "Git 인증 거부"),
            ("The requested URL returned error: 403", "쓰기 또는 branch 권한 거부"),
            ("repository not found", "저장소 주소 또는 접근 권한"),
            ("Could not resolve host", "DNS 조회 실패"),
            ("SSL certificate problem", "TLS 인증서 검증 실패"),
            ("Failed to connect", "Git 서버 연결 실패"),
            ("non-fast-forward", "원격 branch가 앞서 있음"),
            ("unrecognized failure", "Git 저장소·인증·네트워크 확인 필요"),
        )
        for detail, expected in fixtures:
            result = subprocess.CompletedProcess([], 128, b"private-output-fixture", (detail + " private-token-fixture").encode())
            with self.subTest(detail=detail), patch.object(self.installer, "run", return_value=result):
                with self.assertRaises(mod.InstallError) as caught:
                    self.installer.git("push", "--dry-run", "https://private-user:private-token-fixture@example.invalid/repo", "HEAD:refs/heads/site")
                message = str(caught.exception)
                self.assertIn(expected, message)
                self.assertIn("push 사전 검사(dry-run)", message)
                self.assertNotIn("private-", message + "\n".join(caught.exception.next_steps))
                self.assertIs(self.installer.git("diff", check=False), result)

    def test_default_plan_never_changes_host_or_env(self):
        # 계획이 호스트·env를 바꾸지 않는지만 본다. 외부 IdP 대조는 sadp-installer-test가 mock으로 본다.
        result = subprocess.run(["bash", "./sadp", "--install", "--skip-idp-verify", "--env-file", str(self.env)],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[PLAN]", result.stdout)
        self.assertEqual(self.env.read_text(), EXAMPLE)

    def test_staging_to_production_to_https_in_one_run(self):
        self.installer.finish_tls()
        steps = [e for e in self.installer.events if e[0] in ("cluster", "publish")]
        self.assertEqual(steps, [("cluster", "staging", False), ("publish", "production", False),
                                 ("cluster", "production", False), ("publish", "production", True),
                                 ("cluster", "production", True)])
        values = mod.site.parse_env(self.env)
        self.assertEqual(values["ACME_STAGING_VERIFIED"], "true")
        self.assertEqual(values["EXISTING_GATEWAY_TLS_READY"], "true")
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)

    def test_failed_platform_does_not_advance_env(self):
        self.installer.fail_phase = True
        with self.assertRaises(mod.InstallError):
            self.installer.finish_tls()
        self.assertEqual(self.env.read_text(), EXAMPLE)

    def test_stale_ready_condition_does_not_advance_env(self):
        self.installer.bad_certificate = True
        with self.assertRaises(mod.InstallError) as caught:
            self.installer.finish_tls()
        self.assertEqual(caught.exception.next_steps, mod.CERTIFICATE_NEXT)
        self.assertEqual(self.env.read_text(), EXAMPLE)

    def test_resume_production_does_not_reissue_staging(self):
        mod.atomic_env_update(self.env, {"ACME_STAGING_VERIFIED": "true", "TLS_ISSUER_MODE": "production"})
        self.installer.reload()
        self.installer.finish_tls()
        self.assertNotIn(("cluster", "staging", False), self.installer.events)

    def test_provided_tls_skips_acme_promotion(self):
        mod.atomic_env_update(self.env, {"TLS_SOURCE": "provided", "EXISTING_GATEWAY_TLS_READY": "true"})
        self.installer.reload()
        self.installer.finish_tls()
        self.assertEqual(len(self.installer.events), 1)

    def test_invalid_tls_transition_is_atomic(self):
        with self.assertRaises(mod.site.ConfigError):
            mod.atomic_env_update(self.env, {"TLS_ISSUER_MODE": "production"})
        self.assertEqual(self.env.read_text(), EXAMPLE)

    def test_drain_failure_prevents_configuration_and_restart(self):
        i = self.installer
        i.fail_drain = True
        with self.assertRaises(mod.InstallError):
            i.restart_node("worker", lambda: i.events.append(("configure",)), lambda: i.events.append(("restart",)))
        self.assertFalse(any(e[0] in ("configure", "restart", "uncordon") for e in i.events))

    def test_restart_failure_keeps_node_cordoned(self):
        def fail():
            raise mod.InstallError("restart failed")
        with self.assertRaises(mod.InstallError):
            self.installer.restart_node("worker", lambda: None, fail)
        self.assertFalse(any(e[0] == "uncordon" for e in self.installer.events))

    def test_success_uncordons_only_after_ready(self):
        i = self.installer
        i.restart_node("worker", lambda: i.events.append(("configure",)), lambda: i.events.append(("restart",)))
        self.assertEqual([e[0] for e in i.events],
                         ["get", "annotate", "drain", "configure", "restart", "ready", "uncordon", "annotate"])

    def test_failed_attempt_cordon_is_released_on_next_success(self):
        i = self.installer
        with self.assertRaises(mod.InstallError):
            i.restart_node("worker", lambda: None, Mock(side_effect=mod.InstallError("restart failed")))
        node = i.node("worker")
        self.assertTrue(node["spec"]["unschedulable"])
        self.assertEqual(node["metadata"]["annotations"], {mod.INSTALL_CORDON_ANNOTATION: "true"})
        self.assertNotIn(("uncordon", "worker"), i.events)
        i.events.clear()
        with redirect_stdout(io.StringIO()) as output:
            i.restart_node("worker", lambda: None, lambda: None)
        self.assertIn("[INFO] worker: 이전 설치 실행이 남긴 cordon을 이어받음", output.getvalue())
        self.assertEqual(i.events[1], ("annotate", "node", "worker", mod.INSTALL_CORDON_ANNOTATION + "=true", "--overwrite"))
        self.assertEqual(i.events[-2:], [("uncordon", "worker"), ("annotate", "node", "worker", mod.INSTALL_CORDON_ANNOTATION + "-")])
        self.assertFalse(node["spec"]["unschedulable"])
        self.assertEqual(node["metadata"]["annotations"], {})

    def test_existing_cordon_is_preserved(self):
        i = self.installer
        i.node("worker")["spec"]["unschedulable"] = True
        i.restart_node("worker", lambda: None, lambda: None)
        self.assertFalse(any(e[0] in ("uncordon", "annotate") for e in i.events))
        self.assertTrue(i.node("worker")["spec"]["unschedulable"])

    def test_ssh_uses_noninteractive_strict_host_verification(self):
        i = self.installer
        i.cfg["installer"]["sshUser"] = "operator"
        with patch.object(i, "run") as run:
            i.ssh("192.0.2.1", "systemctl restart rke2-agent")
        args = run.call_args.args[0]
        self.assertIn("StrictHostKeyChecking=yes", args)
        self.assertIn("BatchMode=yes", args)
        self.assertIn("sudo -n env -u BASH_ENV -u ENV bash --noprofile --norc -ceu", args[-1])

    def test_remote_shell_skips_interactive_startup_and_preserves_stdin(self):
        startup = Path(self.temp.name) / "startup.bash"
        startup.write_text('printf "%s" "$PS1"\nexit 99\n')
        # 오류 문구를 비교하므로 bash 메시지 번역(ko_KR 등)을 끈다.
        environment = dict(os.environ, BASH_ENV=str(startup), ENV=str(startup), LC_ALL="C", LANGUAGE="")
        for key in ("PS1", "SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY"):
            environment.pop(key, None)
        broken = subprocess.run(["bash", "-ceu", "true"], env=environment, stdin=subprocess.DEVNULL, capture_output=True)
        self.assertIn(b"PS1: unbound variable", broken.stderr)
        self.installer.cfg["installer"]["sshUser"] = "root"
        payload = b"archive-fixture\x00bytes"
        with patch.object(self.installer, "run") as run:
            self.installer.ssh("192.0.2.1", "cat", input=payload, capture=True)
        command = shlex.split(run.call_args.args[0][-1])
        result = subprocess.run(command, env=environment, input=payload, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, payload)
        self.assertEqual(result.stderr, b"")
        failed = subprocess.run(command[:-1] + ["false; echo should-not-run"], env=environment, capture_output=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertNotIn(b"should-not-run", failed.stdout)

    def test_internal_only_never_disables_control_plane_external_check(self):
        self.installer.cfg["interfaces"]["workersInternalOnly"] = True
        self.assertIn("--internal-only", self.installer.interface_check_args("192.0.2.1", worker=True))
        self.assertNotIn("--internal-only", self.installer.interface_check_args("192.0.2.1", worker=False))
        with patch.object(self.installer, "ssh") as ssh:
            self.installer.preflight_worker("worker-fixture", "192.0.2.1")
        command = shlex.split(ssh.call_args.args[1])
        self.assertIn("--internal-only", command)
        self.assertEqual(command[:2], ["python3", "-c"])

    def test_worker_preflight_identifies_failed_check_and_stops(self):
        expected = "worker-fixture"
        with patch.object(self.installer, "ssh") as ssh:
            self.installer.preflight_worker(expected, "192.0.2.1")
        script = ssh.call_args_list[0].args[1]
        setup = r"""
hostname() { if [[ $SCENARIO == hostname ]]; then echo other-worker; else echo worker-fixture; fi; }
systemctl() { [[ $SCENARIO != agent ]]; }
python3() { echo private-response-fixture >&2; [[ $SCENARIO != yaml ]]; }
command() {
  if [[ $SCENARIO == python && $2 == python3 || $SCENARIO == tar && $2 == tar ]]; then return 1; fi
  builtin command "$@"
}
"""
        for scenario, label in (("hostname", "hostname 일치"), ("agent", "rke2-agent 실행"),
                                ("python", "Python3"), ("yaml", "PyYAML"), ("tar", "tar"), ("ok", "")):
            with self.subTest(scenario=scenario):
                result = subprocess.run(["bash", "--noprofile", "--norc", "-ceu", setup + script],
                                        env=dict(os.environ, SCENARIO=scenario, BASH_ENV=""),
                                        capture_output=True, text=True)
                self.assertNotIn("private-response-fixture", result.stdout + result.stderr)
                if label:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("worker " + expected + ": " + label + " 검사 실패", result.stderr)
                    self.assertIn("\n[NEXT] ", result.stderr)
                    self.assertNotIn("[OK] worker " + expected + ": " + label, result.stdout)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(len(result.stdout.splitlines()), 5)

    def test_ssh_failure_identifies_target_without_remote_script(self):
        self.installer.cfg["installer"]["sshUser"] = "root"
        with patch.object(self.installer, "run", side_effect=mod.InstallError("ssh 단계 실패(exit=1)")):
            name, address = self.installer.cfg["nodes"]["workers"][0]
            with self.assertRaises(mod.InstallError) as caught:
                self.installer.ssh(address, "private-script-fixture")
        self.assertIn(name, str(caught.exception))
        self.assertNotIn(address, str(caught.exception))
        self.assertNotIn("private-script-fixture", str(caught.exception))

    def test_parser_rejects_ssh_option_injection(self):
        values = mod.site.parse_env(self.env)
        values["SADP_SSH_USER"] = "-oProxyCommand=bad"
        with self.assertRaises(mod.site.ConfigError):
            mod.site.validate(values)

    def test_parser_accepts_only_push_token_path(self):
        values = mod.site.parse_env(self.env)
        values["SADP_GIT_PUSH_TOKEN_FILE"] = "/etc/sadp/secrets/git-write"
        self.assertEqual(mod.site.validate(values)["installer"]["pushTokenFile"], values["SADP_GIT_PUSH_TOKEN_FILE"])
        values["SADP_GIT_PUSH_TOKEN_FILE"] = "relative/file"
        with self.assertRaises(mod.site.ConfigError):
            mod.site.validate(values)

    def test_all_snapshots_before_publish_and_nodes_before_cluster(self):
        i = self.installer
        i.state = Path(self.temp.name) / "state"
        events = []

        def run(args, **kwargs):
            events.append(tuple(str(a) for a in args))
            return subprocess.CompletedProcess(args, 0, b"")

        with patch.object(i, "preflight", side_effect=lambda: events.append(("preflight",))), \
             patch.object(i, "run", side_effect=run), \
             patch.object(i, "ssh", side_effect=lambda *a, **kw: events.append(("ssh-check",))), \
             patch.object(i, "publish", side_effect=lambda: events.append(("publish",))), \
             patch.object(i, "nodes", side_effect=lambda: events.append(("nodes",))), \
             patch.object(i, "finish_tls", side_effect=lambda: events.append(("cluster",))):
            for i.resume in (False, True):
                with self.subTest(resume=i.resume):
                    events.clear()
                    i.install()
                    labels = [e[0] for e in events]
                    self.assertLess(labels.index("preflight"), labels.index("publish"))
                    self.assertLess(labels.index("/usr/local/bin/rke2"), labels.index("publish"))
                    self.assertLess(labels.index("publish"), labels.index("nodes"))
                    self.assertLess(labels.index("nodes"), labels.index("cluster"))
        self.assertEqual(i.process_env["SADP_INSTALL_ALL"], "true")

    def test_push_failure_prevents_host_changes(self):
        i = self.installer
        i.state = Path(self.temp.name) / "state"
        with patch.object(i, "preflight"), patch.object(i, "ssh"), \
             patch.object(i, "git", side_effect=mod.InstallError("push denied")), \
             patch.object(i, "nodes") as nodes, patch.object(i, "finish_tls") as cluster:
            with self.assertRaises(mod.InstallError):
                i.install()
        nodes.assert_not_called()
        cluster.assert_not_called()

    def test_workers_finish_before_control_plane_restart(self):
        i = self.installer
        i.node_name = i.cfg["nodes"]["controlHostname"]
        completed = []
        with patch.object(i, "node_inputs", return_value="1" * 64), \
             patch.object(i, "prepare_workers"), patch.object(i, "run"), patch.object(i, "ssh"), \
             patch.object(i, "restart_node", side_effect=lambda name, *_: completed.append(name)):
            i.nodes()
        self.assertEqual(completed, [name for name, _ in i.cfg["nodes"]["workers"]] + [i.node_name])

    def test_single_server_needs_no_ssh(self):
        i = self.installer
        i.cfg["nodes"]["workers"] = []
        with patch.object(i, "node_inputs", return_value="1" * 64), patch.object(i, "prepare_workers"), patch.object(i, "run"), \
             patch.object(i, "ssh") as ssh, patch.object(i, "restart_node") as restart:
            i.nodes()
        ssh.assert_not_called()
        self.assertEqual(restart.call_count, 1)

    def git_fixture(self):
        repo = Path(self.temp.name) / "repo"
        repo.mkdir()
        def git(*args):
            return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                                  cwd=repo, check=True, capture_output=True).stdout
        git("init", "-b", "main")
        (repo / "contract.yaml").write_text("old: value\n")
        git("add", "contract.yaml")
        git("commit", "-m", "base")
        return repo, git

    @contextmanager
    def simulated_nodes(self):
        i = self.installer
        repo, git = self.git_fixture()
        contract = repo / "contracts/platform-production.yaml"
        contract.parent.mkdir()
        contract.write_text("spec: {}\n")
        git("add", "contracts")
        git("commit", "-m", "node input contract")
        run = i.run

        def simulate_run(args, **kwargs):
            if args[0] == "git":
                return run(args, **kwargs)
            i.events.append(tuple(args))
            return subprocess.CompletedProcess(args, 0, b"")

        with patch.object(mod, "ROOT", repo), patch.object(i, "run", side_effect=simulate_run), redirect_stdout(io.StringIO()), \
             patch.object(i, "ssh", side_effect=lambda address, script, **kw: i.events.append(("ssh", script))):
            yield repo, git

    def test_resume_skips_completed_nodes_with_same_inputs(self):
        i = self.installer
        i.cfg["network"]["idpRelay"] = True
        with self.simulated_nodes() as (repo, git):
            i.nodes()
            self.assertIn(("systemctl", "restart", "docker"), i.events)
            (repo / "readme").write_text("노드 입력 밖의 변경")
            git("add", "readme")
            git("commit", "-m", "docs")
            i.events.clear()
            i.resume = True
            with redirect_stdout(io.StringIO()) as output:
                i.nodes()
            for name in (i.node_name, *dict(i.cfg["nodes"]["workers"])):
                self.assertIn(f"[SKIP] {name}: 같은 노드 입력으로 이미 설정·재시작 완료(--resume)", output.getvalue())
            self.assertTrue(all(e[:2] == ("get", "node") for e in i.events))

    def test_resume_reruns_when_node_inputs_change(self):
        i = self.installer
        with self.simulated_nodes() as (repo, git):
            i.nodes()
            i.resume = True
            for path in mod.NODE_INPUT_PATHS:
                with self.subTest(path=path):
                    file = repo / path if path.endswith(".yaml") else repo / path / "input"
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text("new")
                    git("add", path)
                    git("commit", "-m", "change input")
                    i.events.clear()
                    i.nodes()
                    self.assertEqual(sum(e[0] == "drain" for e in i.events), 1 + len(i.cfg["nodes"]["workers"]))
            mod.atomic_env_update(self.env, {"INTERNAL_INTERFACE": "lan0"})
            i.reload()
            i.events.clear()
            i.fail_drain = True
            with self.assertRaises(mod.InstallError):
                i.nodes()
            self.assertEqual(json.loads((i.state / "install-progress.json").read_text())["nodesDone"], [])

    def test_resume_does_not_skip_unready_or_cordoned_node(self):
        i = self.installer
        first, second = [name for name, _ in i.cfg["nodes"]["workers"]]
        with self.simulated_nodes():
            i.nodes()
            i.resume = True
            i.node(first)["status"]["conditions"][0]["status"] = "False"
            i.node(second)["spec"]["unschedulable"] = True
            i.node(i.node_name)["metadata"]["annotations"][mod.INSTALL_CORDON_ANNOTATION] = "false"
            i.events.clear()
            i.nodes()
            self.assertEqual([e[1] for e in i.events if e[0] == "drain"], [first, second, i.node_name])
            self.assertTrue(i.node(second)["spec"]["unschedulable"])
            self.assertIn(("systemctl", "restart", "docker"), i.events)

    def test_without_resume_all_nodes_restart(self):
        i = self.installer
        with self.simulated_nodes():
            i.nodes()
            i.events.clear()
            i.nodes()
            self.assertEqual([e[1] for e in i.events if e[0] == "drain"],
                             [*dict(i.cfg["nodes"]["workers"]), i.node_name])

    def test_failed_docker_check_resumes_control_only(self):
        i = self.installer
        workers = set(dict(i.cfg["nodes"]["workers"]))
        with self.simulated_nodes():
            i.nodes()
            run = i.run

            def fail_docker(args, **kwargs):
                if args[-1] == "--check":
                    raise mod.InstallError("Docker proxy check failed")
                return run(args, **kwargs)

            with patch.object(i, "run", side_effect=fail_docker), self.assertRaises(mod.InstallError):
                i.nodes()
            recorded = json.loads((i.state / "install-progress.json").read_text())
            self.assertEqual(set(recorded["nodesDone"]), workers)
            i.events.clear()
            i.resume = True
            i.nodes()
            self.assertEqual([e[1] for e in i.events if e[0] == "drain"], [i.node_name])
            self.assertIn(("systemctl", "restart", "docker"), i.events)

    def test_progress_file_contains_no_env_values(self):
        i = self.installer
        self.env.write_text(EXAMPLE + "\n# private-env-content-fixture\n")
        with self.simulated_nodes():
            i.nodes()
        path = i.state / "install-progress.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        content = path.read_text()
        record = json.loads(content)
        self.assertEqual(set(record), {"version", "nodeInputs", "nodesDone", "updatedAt"})
        self.assertEqual(record["version"], 2)
        self.assertRegex(record["nodeInputs"], "^[0-9a-f]{64}$")
        self.assertEqual(set(record["nodesDone"]), {i.node_name, *dict(i.cfg["nodes"]["workers"])})
        self.assertEqual(mod.datetime.fromisoformat(record["updatedAt"]).tzinfo, mod.timezone.utc)
        for private in ("private-env-content-fixture", i.cfg["forgejo"]["repoURL"], i.cfg["nodes"]["controlIP"]):
            self.assertNotIn(private, content)

    def test_resume_plan_only_reads_progress(self):
        i = self.installer
        i.resume = True
        with self.simulated_nodes(), redirect_stdout(io.StringIO()) as output:
            i.plan()
            path = i.state / "install-progress.json"
            self.assertFalse(path.exists())
            self.assertIn("기록 없음", output.getvalue())
            i.nodes()
            before = (path.read_bytes(), path.stat().st_mtime_ns)
            i.events.clear()
            with redirect_stdout(io.StringIO()) as plan:
                i.plan()
            self.assertEqual(i.events, [])
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
            self.assertIn("[PLAN] --resume", plan.getvalue())
            self.assertIn(i.node_name, plan.getvalue())

    def test_node_inputs_change_when_install_env_mapping_changes(self):
        i = self.installer
        with self.simulated_nodes():
            baseline = i.node_inputs()
            self.env.write_text(EXAMPLE + "\n# 출력에 영향을 주지 않는 주석\n")
            i.reload()
            self.assertEqual(i.node_inputs(), baseline)
            mapping = mod.site.install_env(i.cfg)
            current = f"INTERNAL_INTERFACE={i.cfg['interfaces']['internal']}\n"
            self.assertIn(current, mapping)
            for changed in (mapping.replace(current, "INTERNAL_INTERFACE=lan0\n"), mapping + "NEW_NODE_INPUT=a=b\n"):
                with patch.object(mod.site, "install_env", return_value=changed):
                    self.assertNotEqual(i.node_inputs(), baseline)

    def test_node_inputs_ignore_site_install_env_snapshot_only(self):
        i = self.installer
        with self.simulated_nodes() as (repo, git):
            directory = repo / "platform/network"
            directory.mkdir(parents=True)
            snapshot = directory / "site-install.env"
            proxy = directory / "proxy.env"
            snapshot.write_text("EXISTING_GATEWAY_TLS_READY=false\n")
            proxy.write_text("PROXY=A\n")
            git("add", "platform")
            git("commit", "-m", "network inputs")
            baseline = i.node_inputs()
            snapshot.write_text("EXISTING_GATEWAY_TLS_READY=true\n")
            git("commit", "-am", "TLS snapshot")
            self.assertEqual(i.node_inputs(), baseline)
            proxy.write_text("PROXY=B\n")
            git("commit", "-am", "proxy update")
            self.assertNotEqual(i.node_inputs(), baseline)
            before_chmod = i.node_inputs()
            git("update-index", "--chmod=+x", "platform/network/proxy.env")
            git("commit", "-m", "mode only")
            self.assertNotEqual(i.node_inputs(), before_chmod)

    def test_v1_progress_record_triggers_full_rerun_with_info(self):
        i = self.installer
        i.resume = True
        with self.simulated_nodes():
            i.nodes()
            path = i.state / "install-progress.json"
            record = json.loads(path.read_text())
            record["version"] = 1
            path.write_text(json.dumps(record))
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(i.completed_nodes(i.node_inputs()), set())
            self.assertIn("[INFO] 설치 진행 기록 형식이 갱신되어 이번 적용은 모든 노드를 다시 설정합니다", out.getvalue())
            self.assertEqual(err.getvalue(), "")
            i.events.clear()
            i.nodes()
            restarted = [e[1] for e in i.events if e[0] == "drain"]
            self.assertEqual(restarted, [*dict(i.cfg["nodes"]["workers"]), i.node_name])
            self.assertEqual(json.loads(path.read_text())["version"], 2)
            for invalid in ({"version": True}, {"version": 3}, {"version": 2, "nodesDone": "invalid"}):
                path.write_text(json.dumps(invalid))
                with self.subTest(invalid=invalid), redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(i.completed_nodes(i.node_inputs()), set())
                    self.assertIn("[WARN]", err.getvalue())

    def test_irrelevant_fields_not_read_by_node_phase(self):
        shell = (ROOT / "scripts/install/sadp-install.sh").read_text()
        start = shell.index("if [[ ${PHASE} == node || ${PHASE} == all ]]")
        end = shell.index("if [[ ${PHASE} == node ]]", start)
        sources = {"sadp-install.sh --phase node": shell[start:end]}
        tracked = subprocess.check_output(["git", "ls-files", "-z", "--", "scripts/node"], cwd=ROOT).decode()
        paths = tracked.rstrip("\0").split("\0") + [
            "scripts/lib/node-interface-preflight.py", "scripts/lib/testbed-common.sh", "scripts/lib/diagnose.py"]
        for path in paths:
            sources[path] = (ROOT / path).read_text()
        excluded = {"existingReady", "ACME_STAGING_VERIFIED", "TLS_ISSUER_MODE", *mod.NODE_IRRELEVANT_INSTALL_KEYS}
        excluded.update(field for _, field in mod.NODE_IRRELEVANT_CONTRACT_FIELDS)
        excluded.update(Path(path).name for path in mod.NODE_INPUT_EXCLUDED_FILES)
        for path, source in sources.items():
            for token in sorted(excluded):
                with self.subTest(path=path, token=token):
                    self.assertNotIn(token, source, f"{path}: {token}이 노드 입력 지문에서 제외되어 있음")

    @contextmanager
    def simulated_preflight(self):
        i = self.installer
        i.cfg["baseDomain"] = "fixture.invalid"
        i.cfg["forgejo"]["repoURL"] = "https://fixture.invalid/repo"
        i.cfg["registry"]["host"] = "fixture.invalid"
        i.cfg["network"]["publicIP"] = "198.18.0.1"
        i.cfg["installer"]["deployApps"] = False

        def git(*args):
            output = i.cfg["forgejo"]["revision"].encode() if args[0] == "branch" else b""
            return subprocess.CompletedProcess(args, 0, output)

        with patch.object(mod.os, "geteuid", return_value=0), patch.object(mod, "private_file"), \
             patch.object(mod, "prepare_oidc_credentials"), patch.object(mod.shutil, "which", side_effect=lambda b: b), \
             patch.object(i, "git", side_effect=git), patch.object(i, "run"):
            yield

    def test_single_preflight_accepts_installer_cordon_and_rejects_operator_cordon(self):
        i = self.installer
        i.cfg["nodes"].update(mode="single", workers=[])
        node = i.node(i.node_name)
        node["spec"]["unschedulable"] = True
        with self.simulated_preflight():
            with self.assertRaises(mod.InstallError) as caught:
                i.preflight()
            self.assertIn("kubectl uncordon", caught.exception.next_steps[0])
            node["metadata"]["annotations"][mod.INSTALL_CORDON_ANNOTATION] = "true"
            i.preflight()
            for effect in ("NoSchedule", "NoExecute"):
                node["spec"]["taints"] = [{"effect": effect}]
                with self.subTest(effect=effect), self.assertRaises(mod.InstallError) as caught:
                    i.preflight()
                self.assertIn("taint", caught.exception.next_steps[0])

    def test_missing_binaries_named_in_failure(self):
        missing = {"helm", "jq", "git"}
        with self.simulated_preflight(), patch.object(mod.shutil, "which", side_effect=lambda b: None if b in missing else b), \
             self.assertRaises(mod.InstallError) as caught:
            self.installer.preflight()
        self.assertEqual(str(caught.exception), "필수 명령 없음: git, helm, jq")
        self.assertIn("versions.lock.yaml", caught.exception.next_steps[0])

    def test_ready_timeout_names_the_node_and_its_unit(self):
        i = self.installer
        for name, unit in ((i.node_name, "rke2-server"), (i.cfg["nodes"]["workers"][0][0], "rke2-agent")):
            with self.subTest(name=name), patch.object(mod.time, "monotonic", side_effect=[0, 601]), \
                 self.assertRaises(mod.InstallError) as caught:
                mod.Installer.wait_node(i, name)
            self.assertIn(f"kubectl describe node {name}", caught.exception.next_steps)
            self.assertIn(f"journalctl -u {unit} -n 200", caught.exception.next_steps[1])
            self.assertIn("--phase all --apply --resume", caught.exception.next_steps[2])

    def test_subprocess_timeout_never_echoes_arguments(self):
        args = ["git", "private-argument-fixture"]
        with patch.object(mod.subprocess, "Popen") as process, patch.object(mod.os, "killpg"), \
             self.assertRaises(mod.InstallError) as caught:
            process.return_value.communicate.side_effect = subprocess.TimeoutExpired(args, 1)
            self.installer.run(args, capture=True)
        self.assertIn("git 단계 시간 초과", str(caught.exception))
        self.assertNotIn("private-argument-fixture", str(caught.exception) + " ".join(caught.exception.next_steps))

    def test_every_install_error_prints_next(self):
        for error, code, steps in (
            (mod.InstallError("실패"), 1, [f"sudo bash ./sadp --doctor --env-file {self.env}"]),
            (mod.InstallError("실패", "실행 확인"), 1, ["실행 확인"]),
            (mod.InstallError("실패", ("첫 작업", "다음 작업")), 1, ["첫 작업", "다음 작업"]),
            (KeyboardInterrupt(), 130, ["kubectl get nodes", "--phase all --apply --resume"]),
        ):
            with self.subTest(error=error), patch.object(mod.sys, "argv", ["all", "--env-file", str(self.env), "--apply"]), \
                 patch.object(mod.os, "geteuid", return_value=0), patch.object(mod.Installer, "install", side_effect=error), \
                 patch.object(mod.signal, "signal"), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(mod.main(), code)
                failure, *actions = stderr.getvalue().splitlines()
                self.assertTrue(failure.startswith("[FAIL] "))
                self.assertEqual(len(actions), len(steps))
                for line, step in zip(actions, steps):
                    self.assertTrue(line.startswith("[NEXT] "))
                    self.assertIn(step, line)

    def test_worker_archive_excludes_untracked_credentials(self):
        repo, _ = self.git_fixture()
        (repo / "private.env").write_text("sensitive fixture")
        captured = []
        i = self.installer
        with patch.object(mod, "ROOT", repo), patch.object(i, "ssh", side_effect=lambda *a, **kw: captured.append(kw["input"])):
            i.prepare_workers()
        with tarfile.open(fileobj=io.BytesIO(captured[0])) as archive:
            self.assertEqual(archive.getnames(), ["contract.yaml"])
        self.assertEqual(captured[1], self.env.read_bytes())

    def test_publish_commits_only_generated_paths_to_real_git_remote(self):
        repo, git = self.git_fixture()
        remote = Path(self.temp.name) / "remote.git"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        i = mod.Installer(self.env)
        i.cfg["forgejo"]["repoURL"] = str(remote)
        original_run = i.run
        def render_or_run(args, **kwargs):
            if args[0] == "python3":
                (repo / "contract.yaml").write_text("generated: value\n")
                (repo / "unrelated.txt").write_text("keep private")
                return subprocess.CompletedProcess(args, 0)
            return original_run(args, **kwargs)
        with patch.object(mod, "ROOT", repo), patch.object(mod.site, "CONTRACT_PATH", repo / "contract.yaml"), \
             patch.object(mod.site, "prepare_updates", return_value={repo / "contract.yaml": "generated: value\n"}), \
             patch.object(mod.site, "GENERATED_PATHS", ()), patch.object(i, "run", side_effect=render_or_run):
            i.publish()
        self.assertEqual(git("show", "--format=", "--name-only", "HEAD").decode().strip(), "contract.yaml")
        self.assertEqual(git("status", "--porcelain").decode().strip(), "?? unrelated.txt")
        self.assertEqual(git("ls-remote", str(remote), "refs/heads/main").decode().split()[0],
                         i.process_env["SADP_INSTALL_REVISION"])

    def test_cluster_apply_initializes_unseals_and_seeds_before_deploy(self):
        for fail_init in (False, True):
            with self.subTest(fail_init=fail_init), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                script = root / "scripts/install/sadp-install.sh"
                script.parent.mkdir(parents=True)
                script.write_text((ROOT / "scripts/install/sadp-install.sh").read_text())
                # 설치기가 source하는 함수 정의 파일은 실물을 쓴다(OnDelete revision 보고).
                library = root / "scripts/lib/openbao-oidc.sh"
                library.parent.mkdir(parents=True)
                library.write_text((ROOT / "scripts/lib/openbao-oidc.sh").read_text())
                token = root / "token"
                token.write_text("fixture only")
                env_file = root / "site.env"
                env_file.write_text(EXAMPLE)
                cfg = mod.site.validate(mod.site.parse_env(env_file))
                cfg["baseDomain"] = "fixture.invalid"
                cfg["forgejo"]["repoURL"] = "https://fixture.invalid/repo/site.git"
                cfg["registry"]["host"] = "registry.fixture.invalid"
                cfg["network"]["publicIP"] = "198.18.0.1"
                cfg["tls"].update(source="provided", existingReady=True)
                cfg["installer"].update(gitops=False, installMonitoring=False, buildImages=False,
                                        portalTokenFile=str(token), registryPullDockerconfig=str(token),
                                        registryPushDockerconfig=str(token))
                values = root / "validated.env"
                values.write_text(mod.site.install_env(cfg))
                bin_dir = root / "bin"
                bin_dir.mkdir()
                executables = {
                    "id": "echo 0\n",
                    "stat": 'if [[ "$2" == "%u" ]]; then echo 0; else echo 600; fi\n',
                    "python3": 'if [[ "$*" == *--print-install-env* ]]; then cat "$VALIDATED_ENV"; fi\n',
                    "kubectl": 'if [[ "$*" == *status.sync.revision* ]]; then printf "%s" "$SADP_INSTALL_REVISION"; '
                               'elif [[ "$*" == *status.sync.status* ]]; then echo Synced; fi\n',
                }
                for name, body in executables.items():
                    path = bin_dir / name
                    path.write_text("#!/usr/bin/env bash\n" + body)
                    path.chmod(0o700)
                paths = ("scripts/verify/verify-squid-egress.sh", "scripts/cluster/install-local-path-storage.sh",
                         "scripts/cluster/preflight.sh", "scripts/node/install-docker-proxy.sh",
                         "scripts/cluster/install-devtron.sh", "scripts/cluster/install-testbed-platform.sh",
                         "scripts/cluster/bootstrap-testbed-services.sh", "scripts/ops/unseal-openbao.sh",
                         "scripts/ops/configure-openbao-oidc.sh", "scripts/cluster/install-portal-backend.sh",
                         "scripts/cluster/deploy-testbed-apps.sh", "scripts/verify/verify-portal-auth.sh",
                         "scripts/verify/verify-testbed.sh")
                for name in paths:
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text('printf "%s\\n" "$0 $*" >> "$CALL_LOG"\n'
                                    'if [[ "$*" == *--init-only* && "$FAIL_INIT" == true ]]; then exit 1; fi\n')
                log = root / "calls"
                environment = dict(os.environ, PATH=str(bin_dir) + ":" + os.environ["PATH"],
                                   VALIDATED_ENV=str(values), CALL_LOG=str(log), FAIL_INIT=str(fail_init).lower(),
                                   SADP_INSTALL_ALL="true", SADP_INSTALL_REVISION="a" * 40,
                                   KUBECTL_BIN=str(bin_dir / "kubectl"), SADP_STATE_DIR=str(root / "state"))
                result = subprocess.run(["bash", str(script), "--phase", "cluster", "--apply",
                                         "--env-file", str(env_file), "--node-name", cfg["nodes"]["controlHostname"]],
                                        env=environment, capture_output=True, text=True)
                self.assertEqual(result.returncode, 1 if fail_init else 0, result.stdout + result.stderr)
                if not fail_init:
                    self.assertIn("OnDelete StatefulSet", result.stdout + result.stderr)
                calls = log.read_text()
                if fail_init:
                    self.assertNotIn("unseal-openbao.sh", calls)
                    self.assertNotIn("deploy-testbed-apps.sh", calls)
                else:
                    sequence = ("--init-only", "unseal-openbao.sh --apply", "--skip-openbao-oidc",
                                "configure-openbao-oidc.sh --apply", "--token-only", "deploy-testbed-apps.sh",
                                "verify-testbed.sh")
                    positions = [calls.index(item) for item in sequence]
                    self.assertEqual(positions, sorted(positions))


class RenderedNodeInputsTest(unittest.TestCase):
    ready = {"TLS_ISSUER_MODE": "production", "ACME_STAGING_VERIFIED": "true", "EXISTING_GATEWAY_TLS_READY": "true"}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        subprocess.run(["git", "clone", "-q", "--local", str(ROOT), str(self.repo)], check=True)
        self.env = self.repo / sadp_test_fixture.EXAMPLE_ENV
        self.contract = self.repo / "contracts/platform-production.yaml"
        self.installer = mod.Installer(self.env)
        root = patch.object(mod, "ROOT", self.repo)
        root.start()
        self.addCleanup(root.stop)

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                                       cwd=self.repo, text=True).strip()

    def render_commit(self, changes):
        # 같은 예제에서 매번 렌더하고 커밋해야 실제 publish 이후의 파일·계약을 비교할 수 있다.
        self.env.write_text(EXAMPLE)
        mod.atomic_env_update(self.env, changes)
        sadp_test_fixture._render(self.repo)
        self.git("add", "-A")
        self.git("commit", "--allow-empty", "-qm", "render inputs")
        self.installer.reload()
        return self.installer.node_inputs()

    def test_node_inputs_stable_across_tls_progress(self):
        staging = self.render_commit({})
        production = self.render_commit({"TLS_ISSUER_MODE": "production", "ACME_STAGING_VERIFIED": "true"})
        self.assertIn("contracts/platform-production.yaml", self.git("diff", "--name-only", "HEAD^", "HEAD").splitlines())
        https = self.render_commit(self.ready)
        self.assertIn("platform/network/site-install.env", self.git("diff", "--name-only", "HEAD^", "HEAD").splitlines())
        self.assertEqual(staging, production)
        self.assertEqual(production, https)

    def test_node_inputs_change_for_node_affecting_env(self):
        baseline = self.render_commit(self.ready)
        revision = self.git("rev-parse", "HEAD")
        workers = mod.site.parse_env(self.env)["WORKER_NODES"]
        renamed = "renamed-worker=" + workers.split("=", 1)[1]
        for key, value in (("IDP_RELAY_ENABLED", "true"), ("GUARDED_INTERFACES", "spare0"),
                           ("CLUSTER_UPSTREAM_DNS", "10.20.30.19:53"), ("WORKER_NODES", renamed),
                           ("INTERNAL_INTERFACE", "lan0")):
            with self.subTest(key=key):
                self.git("switch", "--quiet", "--detach", revision)
                self.assertNotEqual(self.render_commit({**self.ready, key: value}), baseline)

    def test_node_inputs_change_for_contract_fields_read_by_node_scripts(self):
        baseline = self.render_commit(self.ready)
        revision = self.git("rev-parse", "HEAD")
        values = mod.site.parse_env(self.env)
        issuer_changes = {key: values[key].replace("idp.example.invalid", "other-idp.example.invalid")
                          for key in ("OIDC_ISSUER", "OIDC_AUTHORIZATION_ENDPOINT", "OIDC_TOKEN_ENDPOINT", "OIDC_JWKS_URI")}
        provided = {"TLS_SOURCE": "provided", "PROVIDED_CERTIFICATE_PATH": "wildcard/other.pem",
                    "PROVIDED_PRIVATE_KEY_PATH": "wildcard/other-key.pem"}
        for section, field, changes in (("tls", "source", provided), ("identityProvider", "issuer", issuer_changes)):
            with self.subTest(section=section, field=field):
                self.git("switch", "--quiet", "--detach", revision)
                self.assertNotEqual(self.render_commit({**self.ready, **changes}), baseline)
                value = mod.site.yaml.safe_load(self.contract.read_bytes())["spec"][section][field]
                # 두 필드는 설치 env에도 들어간다. 계약 필드 하나만 커밋해도 지문이 달라져야 한다.
                self.git("switch", "--quiet", "--detach", revision)
                self.installer.reload()
                contract = mod.site.yaml.safe_load(self.contract.read_bytes())
                self.assertNotEqual(contract["spec"][section][field], value)
                contract["spec"][section][field] = value
                self.contract.write_text(mod.site.yaml.safe_dump(contract))
                self.assertEqual(self.installer.node_inputs(), baseline)
                self.git("commit", "-qam", "change only the contract field")
                self.assertNotEqual(self.installer.node_inputs(), baseline)


class OIDCCredentialsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.directory = self.state / "credentials"
        self.directory.mkdir(mode=0o700)
        self.output = io.StringIO()
        # root 전용 설치 동작은 소유권만 모사하고 실제 파일·권한·링크 처리는 임시 디스크에서 검증한다.
        original = Path.lstat
        def root_stat(path, *args, **kwargs):
            result = list(original(path, *args, **kwargs))
            result[4:6] = [0, 0]
            return os.stat_result(result)
        for context in (patch.object(Path, "lstat", root_stat),
                        patch.object(mod.os, "geteuid", return_value=0),
                        patch.object(mod.os, "fchown"), redirect_stdout(self.output)):
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)

    def path(self, name):
        return self.directory / f"oidc-{name}-client-secret"

    def test_shared_asks_once_and_ignores_legacy_files(self):
        self.path("portal").write_text("legacy")
        self.path("portal").chmod(0o600)
        with patch.object(mod.getpass, "getpass", side_effect=["shared-fixture"] * 2) as prompt:
            mod.prepare_oidc_credentials(self.state, interactive=True, shared=True)
            self.assertEqual(prompt.call_count, 2)
        self.assertEqual(self.path("shared").read_text(), "shared-fixture")
        self.assertEqual(self.path("portal").read_text(), "legacy")
        self.assertFalse(self.path("secure-demo").exists())
        self.assertFalse(self.path("openbao").exists())
        self.assertNotIn("shared-fixture", self.output.getvalue())
        with patch.object(mod.getpass, "getpass") as prompt:
            mod.prepare_oidc_credentials(self.state, interactive=False, shared=True)
            prompt.assert_not_called()

    def test_missing_noninteractive_lists_all_without_writing(self):
        with patch.object(mod.getpass, "getpass") as prompt:
            with self.assertRaises(mod.InstallError) as caught:
                mod.prepare_oidc_credentials(self.state, interactive=False)
            for name in mod.OIDC_CLIENTS:
                self.assertIn(str(self.path(name)), str(caught.exception))
            prompt.assert_not_called()
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_prompt_only_missing_preserve_existing_and_no_secret_output(self):
        existing = self.path("portal")
        existing.write_text("existing-fixture")
        existing.chmod(0o600)
        with patch.object(mod.getpass, "getpass", side_effect=["demo-fixture"] * 2 + ["bao-fixture"] * 2) as prompt:
            mod.prepare_oidc_credentials(self.state, interactive=True)
            self.assertEqual(prompt.call_count, 4)
        self.assertEqual(existing.read_text(), "existing-fixture")
        for name, expected in (("secure-demo", "demo-fixture"), ("openbao", "bao-fixture")):
            self.assertEqual(self.path(name).read_text(), expected)
            self.assertEqual(self.path(name).stat().st_mode & 0o777, 0o600)
            self.assertNotIn(expected, self.output.getvalue())
        with patch.object(mod.getpass, "getpass") as prompt:
            mod.prepare_oidc_credentials(self.state, interactive=False)
            prompt.assert_not_called()

    def test_mismatch_retries_only_current_and_cancel_keeps_completed(self):
        with patch.object(mod.getpass, "getpass", side_effect=["one", "two", "demo", "demo", ""]):
            with self.assertRaises(mod.InstallError):
                mod.prepare_oidc_credentials(self.state, interactive=True)
        self.assertEqual(self.path("secure-demo").read_text(), "demo")
        self.assertFalse(self.path("portal").exists())
        self.assertFalse(list(self.directory.glob(".oidc-*")))

    def test_symlink_and_broad_permissions_are_not_replaced(self):
        path = self.path("secure-demo")
        path.symlink_to(self.state / "absent")
        with self.assertRaises(mod.InstallError):
            mod.prepare_oidc_credentials(self.state, interactive=True)
        self.assertTrue(path.is_symlink())
        path.unlink()
        path.write_text("existing")
        path.chmod(0o644)
        with self.assertRaises(mod.InstallError):
            mod.prepare_oidc_credentials(self.state, interactive=True)
        self.assertEqual(path.read_text(), "existing")

    def test_echo_fallback_and_eof_never_write(self):
        for error in (mod.getpass.GetPassWarning, EOFError):
            with patch.object(mod.getpass, "getpass", side_effect=error):
                with self.assertRaises(mod.InstallError):
                    mod.prepare_oidc_credentials(self.state, interactive=True)
            self.assertEqual(list(self.directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
