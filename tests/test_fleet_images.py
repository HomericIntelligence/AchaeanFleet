"""Executable contracts for offline Fleet image builds; no daemon is required."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import os
import io
import importlib.util
import tarfile
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
PIN = "sha256:" + "a" * 64


class FleetImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.bundle = self.work / "bundle"
        self.bundle.mkdir()
        wheel = "homericintelligence_hephaestus-1.0-py3-none-any.whl"
        data = b"unit-test dependency bytes; not an executable wheel"
        (self.bundle / wheel).write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        (self.bundle / "requirements.txt").write_text(
            f"HomericIntelligence-Hephaestus==1.0 --hash=sha256:{digest}\n"
        )
        self.manifest = {
            "schema": "hi/fleet-image-bundle/v1",
            "platform": "linux/arm64",
            "hephaestus_revision": "b" * 40,
            "files": {
                file.name: hashlib.sha256(file.read_bytes()).hexdigest()
                for file in self.bundle.iterdir()
            },
        }
        self.save_manifest()

    def save_manifest(self):
        (self.bundle / "bundle.json").write_text(json.dumps(self.manifest))

    def command(self, *extra, via_just=False):
        prefix = ["just", "fleet-image-plan"] if via_just else [
            sys.executable, "-m", "hephaestus.fleet_image", "plan"
        ]
        return subprocess.run(
            [*prefix,
             "--platform", "linux/arm64", "--bundle", str(self.bundle),
             "--node-base", "node@" + PIN,
             "--runtime-base", "fleet-toolchain@" + PIN,
             "--sbom-generator", "scanner@" + PIN,
             "--output", str(self.work / "output"), *extra],
            cwd=ROOT, capture_output=True, text=True,
        )

    def test_plan_exports_attested_oci_without_publish_or_credentials(self):
        result = self.command()
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        command = plan["command"]
        self.assertEqual(command[:3], ["docker", "buildx", "build"])
        self.assertIn("type=sbom,generator=scanner@" + PIN, command)
        self.assertIn("--provenance=mode=max", command)
        self.assertIn("hephaestus_bundle=" + str(self.bundle), command)
        self.assertTrue(any(value.startswith("type=oci,dest=") for value in command))
        self.assertNotIn("--push", command)
        self.assertNotIn("--load", command)
        self.assertIsNone(plan["image_digest"])
        self.assertFalse((self.work / "output").exists())

    def test_just_plan_preserves_paths_with_spaces(self):
        self.bundle = self.bundle.rename(self.work / "bundle inputs")
        output = self.work / "image output"
        result = self.command("--output", str(output), via_just=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertIn("hephaestus_bundle=" + str(self.bundle), plan["command"])
        self.assertIn("type=oci,dest=" + str(output / "image.oci.tar"), plan["command"])
        self.assertFalse(output.exists())

    def test_each_export_has_a_private_name_for_buildkit_attestation_subjects(self):
        names = set()
        for platform in ("linux/amd64", "linux/arm64"):
            self.manifest["platform"] = platform
            self.save_manifest()
            for target in ("worker", "build-tools"):
                with self.subTest(platform=platform, target=target):
                    result = self.command("--platform", platform, "--target", target)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    command = json.loads(result.stdout)["command"]
                    self.assertIn("--tag", command,
                                  "BuildKit leaves in-toto subjects empty for unnamed OCI exports")
                    name = command[command.index("--tag") + 1]
                    self.assertRegex(name, r"^localhost/[a-z0-9/-]+:[a-z0-9._-]+$")
                    names.add(name)
                    self.assertNotIn("--push", command)
                    self.assertNotIn("--load", command)
        self.assertEqual(len(names), 4, "targets and platforms need distinct private export names")

    def test_changed_dependency_is_rejected_before_build(self):
        (self.bundle / "requirements.txt").write_text("unexpected input")
        result = self.command()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("digest mismatch", result.stderr)

    def test_bundle_command_records_real_dependency_bytes(self):
        output = self.work / "prepared"
        result = subprocess.run(
            [sys.executable, "-m", "hephaestus.fleet_image", "bundle",
             "--platform", "linux/arm64", "--wheelhouse", str(self.bundle),
             "--requirements", str(self.bundle / "requirements.txt"),
             "--hephaestus-revision", "b" * 40, "--output", str(output)],
            cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        recorded = json.loads((output / "bundle.json").read_text())
        self.assertEqual(recorded["files"], self.manifest["files"])
        self.assertEqual(recorded["platform"], "linux/arm64")

    def test_unlisted_credential_is_not_sent_to_builder(self):
        (self.bundle / "auth.json").write_text("private")
        result = self.command()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected bundle files", result.stderr)

    def test_wrong_architecture_and_mutable_base_are_rejected(self):
        for args in [("--platform", "linux/amd64"),
                     ("--node-base", "node:latest")]:
            with self.subTest(args=args):
                self.assertNotEqual(self.command(*args).returncode, 0)

    def test_remote_requirement_cannot_bypass_offline_contract(self):
        path = self.bundle / "requirements.txt"
        path.write_text("evil @ https://example.invalid/package.whl\n")
        self.manifest["files"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.save_manifest()
        result = self.command()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("exact package pin", result.stderr)

    def test_dependency_symlink_is_rejected(self):
        path = self.bundle / "requirements.txt"
        content = path.read_bytes()
        path.unlink()
        outside = self.work / "outside"
        outside.write_bytes(content)
        path.symlink_to(outside)
        result = self.command()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("regular file", result.stderr)

    def test_codex_image_contract_uses_pinned_noninteractive_flag(self):
        dockerfile = (ROOT / "vessels/codex/Dockerfile").read_text()
        self.assertIn("@openai/codex@0.179.0", dockerfile)
        self.assertNotIn("AGENT_HEADLESS_FLAG=--yes", dockerfile)

    def test_pyxis_worker_requires_trixie_and_carries_nested_engine_support(self):
        trixie = ("docker.io/library/python@sha256:"
                  "e123d49d13f666b842ae2b925bf30703910481c67c89edc0a6b42e09d2b2168d")
        result = self.command("--target", "worker-pyxis", "--runtime-base", trixie)
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertIn("vessels/fleet/crun", plan["source_files"])
        self.assertIn("vessels/fleet/pyxis-entrypoint.sh", plan["source_files"])
        self.assertIn("localhost/homeric-fleet-worker-pyxis:arm64", plan["command"])
        rejected = self.command("--target", "worker-pyxis")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("python:3.13-slim-trixie", rejected.stderr)
        dockerfile = (ROOT / "vessels/fleet/Dockerfile").read_text()
        self.assertIn("FROM runtime AS worker-pyxis", dockerfile)
        self.assertIn("podman crun conmon slirp4netns", dockerfile)
        self.assertIn("COPY --chmod=0555 vessels/fleet/crun /usr/bin/crun", dockerfile)
        self.assertIn("/opt/fleet-pyxis-entrypoint.sh", dockerfile)
        entrypoint = (ROOT / "vessels/fleet/pyxis-entrypoint.sh").read_text()
        self.assertIn("/proc/self/uid_map", entrypoint)
        self.assertIn("/proc/self/gid_map", entrypoint)
        self.assertIn("single-id user namespace", entrypoint)
        self.assertIn("codex-cli 0.179.0", entrypoint)
        crun = (ROOT / "vessels/fleet/crun").read_text()
        self.assertIn("--bundle", crun)
        self.assertIn("s/gid=5/gid=0/g", crun)
        self.assertIn("exec /usr/bin/crun.real", crun)

    def test_pyxis_entrypoint_dispatches_cli_and_rejects_version_drift(self):
        tools = self.work / "pyxis-bin"
        tools.mkdir()
        for name, content in {
            "codex": '#!/bin/sh\nprintf "%s\\n" "$TEST_CODEX_VERSION"\n',
            "hephaestus-fleet-worker": '#!/bin/sh\nprintf "%s\\n" "$@"\n',
            "id": '#!/bin/sh\nprintf "1000\\n"\n',
        }.items():
            path = tools / name
            path.write_text(content)
            path.chmod(0o755)
        env = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"],
                   TEST_CODEX_VERSION="codex-cli 0.179.0")
        command = ["sh", str(ROOT / "vessels/fleet/pyxis-entrypoint.sh"), "serve",
                   "--worker-id", "worker-1", "--capacity", "24"]
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), command[2:])
        env["TEST_CODEX_VERSION"] = "codex-cli 0.153.5"
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_pyxis_entrypoint_accepts_only_single_id_namespaced_root_and_preserves_args(self):
        source = (ROOT / "vessels/fleet/pyxis-entrypoint.sh").read_text()
        tools = self.work / "pyxis-root-bin"
        tools.mkdir()
        for name, content in {
            "codex": '#!/bin/sh\nprintf "codex-cli 0.179.0\\n"\n',
            "hephaestus-fleet-worker": '#!/bin/sh\nprintf "%s\\n" "$@"\n',
        }.items():
            path = tools / name
            path.write_text(content)
            path.chmod(0o755)
        for root_uid, uid_map, gid_map in [
            ("0", "         0       4618          1\n", "         0       4618          1\n"),
            ("0", "         0          0 4294967295\n", "         0          0 4294967295\n"),
            ("0", "         0       4618          1\n", "         0          0 4294967295\n"),
        ]:
            id_tool = tools / "id"
            id_tool.write_text(f'#!/bin/sh\nprintf "{root_uid}\\n"\n')
            id_tool.chmod(0o755)
            uid_file = self.work / "uid_map"
            gid_file = self.work / "gid_map"
            uid_file.write_text(uid_map)
            gid_file.write_text(gid_map)
            script = self.work / "pyxis-entrypoint-sim.sh"
            script.write_text(source.replace("/proc/self/uid_map", str(uid_file))
                              .replace("/proc/self/gid_map", str(gid_file)))
            env = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"])
            command = ["sh", str(script), "serve", "--worker-id", "worker-1"]
            result = subprocess.run(command, env=env, capture_output=True, text=True)
            if uid_map.endswith("4618          1\n") and gid_map.endswith("4618          1\n"):
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), command[2:])
            else:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("single-id user namespace", result.stderr)
                self.assertEqual(result.stdout, "")

    def test_worker_entrypoint_dispatches_cli_and_rejects_version_drift(self):
        tools = self.work / "bin"
        tools.mkdir()
        for name, content in {
            "codex": '#!/bin/sh\nprintf "%s\\n" "$TEST_CODEX_VERSION"\n',
            "hephaestus-fleet-worker": '#!/bin/sh\nprintf "%s\\n" "$@"\n',
            "id": '#!/bin/sh\nprintf "%s\\n" "$TEST_UID"\n',
        }.items():
            path = tools / name
            path.write_text(content)
            path.chmod(0o755)
        env = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"],
                   TEST_CODEX_VERSION="codex-cli 0.179.0", TEST_UID="1000")
        command = ["sh", str(ROOT / "vessels/fleet/entrypoint.sh"), "serve",
                   "--worker-id", "worker-1", "--capacity", "24"]
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), command[2:])
        env["TEST_CODEX_VERSION"] = "codex-cli 0.153.5"
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        env.update(TEST_CODEX_VERSION="codex-cli 0.179.0", TEST_UID="0")
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("non-root", result.stderr)

    def test_worker_codex_launcher_keeps_bundled_resources_mounted(self):
        dockerfile = (ROOT / "vessels/fleet/Dockerfile").read_text()
        self.assertIn("COPY --chmod=0555 vessels/fleet/codex /opt/codex-bin/codex", dockerfile)
        self.assertNotIn("ln -s bin/codex /opt/codex-bin/codex", dockerfile)
        self.assertIn('codex-cli 0.179.0', dockerfile)
        self.assertIn("vessels/fleet/codex", (ROOT / "hephaestus/fleet_image.py").read_text())
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "bin").mkdir()
            binary = root / "bin/codex"
            binary.write_text("#!/bin/sh\nprintf 'binary:%s\\n' \"$*\"\n")
            binary.chmod(0o755)
            launcher = root / "codex"
            launcher.write_bytes((ROOT / "vessels/fleet/codex").read_bytes())
            launcher.chmod(0o755)
            result = subprocess.run([str(launcher), "--version", "arg with space"],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "binary:--version arg with space\n")

    def test_tool_archive_checksum_and_selected_binary_are_enforced(self):
        from hephaestus import fleet_image
        self.assertTrue(hasattr(fleet_image, "install_tool_archive"),
                        "Fleet tool installation must verify the archive before extraction")
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w:gz") as archive:
            binary = tarfile.TarInfo("just")
            binary.size = 6
            archive.addfile(binary, io.BytesIO(b"binary"))
            unrelated = tarfile.TarInfo("other")
            unrelated.size = 7
            archive.addfile(unrelated, io.BytesIO(b"ignored"))
        path = self.work / "just.tar.gz"
        path.write_bytes(stream.getvalue())
        output = self.work / "tools"
        output.mkdir()
        fleet_image.install_tool_archive(path, hashlib.sha256(path.read_bytes()).hexdigest(),
                                         "just", output)
        self.assertEqual((output / "just").read_bytes(), b"binary")
        self.assertEqual([file.name for file in output.iterdir()], ["just"])
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            fleet_image.install_tool_archive(path, "0" * 64, "just", output)
        nested_stream = io.BytesIO()
        with tarfile.open(fileobj=nested_stream, mode="w:gz") as archive:
            binary = tarfile.TarInfo("gh_2.108.0_linux_amd64/bin/gh")
            binary.size = 8
            archive.addfile(binary, io.BytesIO(b"ghbinary"))
        nested_path = self.work / "gh.tar.gz"
        nested_path.write_bytes(nested_stream.getvalue())
        nested_digest = hashlib.sha256(nested_path.read_bytes()).hexdigest()
        fleet_image.install_tool_archive(
            nested_path, nested_digest, "gh", output,
            member="gh_2.108.0_linux_amd64/bin/gh")
        self.assertEqual((output / "gh").read_bytes(), b"ghbinary")
        with self.assertRaisesRegex(ValueError, "unsupported tool"):
            fleet_image.install_tool_archive(nested_path, nested_digest, "curl", output)

    def test_fleet_stage_tools_and_runtime_locks_are_pinned(self):
        artifacts = json.loads((ROOT / "vessels/fleet/tool-artifacts.json").read_text())
        gh = artifacts["gh"]
        self.assertEqual(gh["version"], "2.108.0")
        self.assertEqual(gh["linux/amd64"]["sha256"],
                         "09e70fd99387e52be0194131aafbac111d3404970ccc0a936f77654bba5f691e")
        self.assertEqual(gh["linux/arm64"]["sha256"],
                         "46bb1b078dc84ce817b6a14dc1eeb3e1d7c7e6c16f61a84b73ed8a2f4466df02")
        self.assertEqual(gh["linux/amd64"]["member"], "gh_2.108.0_linux_amd64/bin/gh")
        self.assertEqual(gh["linux/arm64"]["member"], "gh_2.108.0_linux_arm64/bin/gh")
        nats = ("nats-py==2.17.0 --hash=sha256:"
                "fc7d01f68957462220d6bdce310cad1707eeb5fbd369903d84217b18ea341c0e")
        for arch in ("amd64", "arm64"):
            lock = (ROOT / f"vessels/fleet/ci/runtime-{arch}.txt").read_text()
            self.assertIn(nats, lock)
        dockerfile = (ROOT / "vessels/fleet/Dockerfile").read_text()
        self.assertIn("/usr/local/bin/gh --version", dockerfile)
        self.assertIn("openssh-client ripgrep curl", dockerfile)
        self.assertIn("command -v ssh ssh-agent ssh-add ssh-keygen rg curl", dockerfile)
        self.assertIn("[automation,nats]", (ROOT / "hephaestus/fleet_ci.py").read_text())

    def test_runtime_probe_contract_reports_stage_tools_for_all_targets(self):
        spec = importlib.util.spec_from_file_location(
            "fleet_runtime_probe_contract", ROOT / "vessels/fleet/ci/runtime_probe.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        artifacts = json.loads((ROOT / "vessels/fleet/tool-artifacts.json").read_text())
        self.assertEqual(module.GH_VERSION, artifacts["gh"]["version"])
        for arch in ("amd64", "arm64"):
            lock = (ROOT / f"vessels/fleet/ci/runtime-{arch}.txt").read_text()
            pins = dict(
                line.split()[0].split("==", 1)
                for line in lock.splitlines()
                if line and not line.startswith("#") and "==" in line
            )
            self.assertEqual(module.NATS_VERSION, pins["nats-py"])

        class Response:
            def __init__(self, stdout="", stderr="", returncode=0):
                self.stdout = stdout
                self.stderr = stderr
                self.returncode = returncode

        responses = {
            "gh": Response(stdout=f"gh version {module.GH_VERSION} (2026-12-16)\n"),
            "ssh": Response(stderr="OpenSSH_9.2p1, OpenSSL 3.0.13\n"),
            "rg": Response(stdout="ripgrep 14.1.0\n"),
            "curl": Response(stdout="curl 8.5.0\n"),
        }
        expected_tools = {
            "gh": {"available": True,
                   "version": f"gh version {module.GH_VERSION} (2026-12-16)"},
            "nats-py": {"available": True, "version": module.NATS_VERSION},
            "ssh-keygen": {"available": True, "version": "OpenSSH_9.2p1, OpenSSL 3.0.13"},
            "rg": {"available": True, "version": "ripgrep 14.1.0"},
            "curl": {"available": True, "version": "curl 8.5.0"},
        }
        fake_path = mock.Mock()
        fake_path.return_value.read_text.return_value = (
            "CapEff:\t0000000000000000\nNoNewPrivs:\t1\n"
        )

        for target in ("worker", "worker-pyxis", "build-tools"):
            with self.subTest(target=target):
                worker = mock.Mock(return_value={"isolation": "worker", "target": target})
                build_tools = mock.Mock(return_value={"recipe": "probe"})
                output = io.StringIO()
                with mock.patch.object(module, "Path", fake_path), \
                        mock.patch.object(module.os, "getuid", return_value=1000), \
                        mock.patch.object(module.os, "umask"), \
                        mock.patch.object(module.shutil, "which", return_value="/usr/bin/tool"), \
                        mock.patch.object(module.importlib.metadata, "version",
                                          return_value=module.NATS_VERSION), \
                        mock.patch.object(module.subprocess, "run",
                                          side_effect=lambda argv, **_: responses[argv[0]]), \
                        mock.patch.object(module, "worker", worker), \
                        mock.patch.object(module, "build_tools", build_tools), \
                        mock.patch.object(sys, "argv", ["runtime_probe.py", target]), \
                        mock.patch.object(sys, "stdout", output):
                    module.main()
                observed = json.loads(output.getvalue())
                self.assertEqual(observed["target"], target)
                self.assertTrue(observed["passed"])
                self.assertEqual(observed["stageTools"], expected_tools)
                if target == "build-tools":
                    worker.assert_not_called()
                    build_tools.assert_called_once_with()
                else:
                    worker.assert_called_once_with(target)
                    build_tools.assert_not_called()

    def test_build_evidence_requires_sbom_and_provenance_bound_to_the_image(self):
        from hephaestus import fleet_image
        self.assertTrue(hasattr(fleet_image, "verify_export"),
                        "Build success must verify the exported attestations")

        def export(predicate_types, subject_override=None, damage_layer=False, claimed="root"):
            blobs = {}

            def blob(data):
                encoded = json.dumps(data).encode()
                checksum = hashlib.sha256(encoded).hexdigest()
                blobs["blobs/sha256/" + checksum] = encoded
                return {"digest": "sha256:" + checksum, "size": len(encoded)}

            layer = blob({"test": "synthetic filesystem layer bytes"})
            layer["mediaType"] = "application/vnd.oci.image.layer.v1.tar+gzip"
            config = blob({"architecture": "arm64", "os": "linux"})
            image = blob({"schemaVersion": 2, "config": config, "layers": [layer]})
            statements = []
            for predicate in predicate_types:
                statement = blob({"_type": "https://in-toto.io/Statement/v0.1",
                                  "subject": [{"digest": {"sha256": subject_override or
                                                          image["digest"].split(":")[1]}}],
                                  "predicateType": predicate, "predicate": {}})
                statement["mediaType"] = "application/vnd.in-toto+json"
                statements.append(statement)
            attestation = blob({"schemaVersion": 2, "layers": statements})
            index = blob({"schemaVersion": 2, "manifests": [image, attestation]})
            blobs["index.json"] = json.dumps({"manifests": [index]}).encode()
            if damage_layer:
                blobs["blobs/sha256/" + layer["digest"].split(":")[1]] = b"corrupt layer"
            path = self.work / "image.oci.tar"
            with tarfile.open(path, "w") as archive:
                for name, data in blobs.items():
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
            return path, {"root": index, "attestation": attestation, "statement": statements[0]}[claimed]["digest"]

        kinds = ["https://spdx.dev/Document", "https://slsa.dev/provenance/v1"]
        path, expected = export(kinds)
        evidence = fleet_image.verify_export(path, expected)
        self.assertEqual(set(evidence["predicate_types"]), set(kinds))
        config_digest = "sha256:" + hashlib.sha256(
            json.dumps({"architecture": "arm64", "os": "linux"}).encode()).hexdigest()
        self.assertEqual(set(evidence.get("image_configs", {}).values()), {config_digest})
        for predicates, subject in [(kinds[:1], None), (kinds, "0" * 64)]:
            with self.subTest(predicates=predicates, subject=subject):
                path, expected = export(predicates, subject)
                with self.assertRaises(ValueError):
                    fleet_image.verify_export(path, expected)
        for claimed in ("attestation", "statement"):
            with self.subTest(claimed=claimed):
                path, expected = export(kinds, claimed=claimed)
                with self.assertRaisesRegex(ValueError, "output root"):
                    fleet_image.verify_export(path, expected)
        path, expected = export(kinds, damage_layer=True)
        with self.assertRaisesRegex(ValueError, "OCI blob"):
            fleet_image.verify_export(path, expected)


if __name__ == "__main__":
    unittest.main()
