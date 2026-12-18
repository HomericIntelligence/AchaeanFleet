"""Regression guard for yq Go-standard-library vulnerability cleanup."""

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]

# These exact v4.55.1 release artifacts were checksum-verified and embed
# go1.27.5 with golang.org/x/net v0.65.0 in their build info (``strings <binary>``).
# Pinning the artifact bytes keeps suppression removal tied to the inspected
# binaries rather than to a mutable version label.
PATCHED_YQ_ARTIFACTS = {
    "amd64": {
        "asset": "yq_linux_amd64",
        "sha256": "6e92be74575f4a03255b0aff9f7fcba37071a26c955387d4f62ca21ed4e190e9",
    },
    "arm64": {
        "asset": "yq_linux_arm64",
        "sha256": "69d0349df0e6b6bcedc7261d4672c09169505fbbbce277e4a20dcec8ee7580e9",
    },
}
FIXED_YQ_CVES = {
    "CVE-2026-39823",
    "CVE-2026-39825",
    "CVE-2026-39826",
    "CVE-2026-56852",
}


def test_fixed_yq_artifacts_do_not_retain_trivy_suppressions() -> None:
    """Known-patched yq bytes must not carry obsolete vulnerability ignores."""
    versions = yaml.safe_load((ROOT / "versions.yml").read_text())
    yq = versions["tools"]["yq"]

    assert yq["version"] == "v4.55.1"
    assert yq["checksums"] == PATCHED_YQ_ARTIFACTS

    ignored_ids = {
        line.strip()
        for line in (ROOT / ".trivyignore").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert FIXED_YQ_CVES.isdisjoint(ignored_ids)
