"""Regression tests for the sharedachaean-lifeboat root image.

The lifeboat is the minimal, digest-pinned Debian root that every AchaeanFleet
base builds on, so each ship of the line transitively carries a lifeboat and the
Hephaestus isolation lane can run any fleet image as a bounded one-shot guest.

These tests require no Docker daemon — they parse Dockerfile text only.
Run with: pytest tests/test_lifeboat.py -v
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
LIFEBOAT = REPO_ROOT / "bases" / "Dockerfile.lifeboat"

# A base image that is expected to build on the shared lifeboat root. The
# python base is intentionally not listed until its runtime is re-provisioned
# onto the lifeboat (tracked separately).
_LIFEBOAT_CONSUMERS = [
    "bases/Dockerfile.minimal",
    "bases/Dockerfile.node",
]

# Package managers / tool installers that must not appear in the lifeboat.
_FORBIDDEN_INSTALL_RE = re.compile(r"\b(apt-get|apt|npm|pip|yum|dnf)\b")


def test_lifeboat_dockerfile_exists() -> None:
    """The shared lifeboat root Dockerfile must be present."""
    assert LIFEBOAT.exists(), "bases/Dockerfile.lifeboat is missing"


def test_lifeboat_from_is_digest_pinned() -> None:
    """The lifeboat root must pin its Debian base to an immutable digest."""
    text = LIFEBOAT.read_text()
    from_lines = [
        line for line in text.splitlines() if line.strip().upper().startswith("FROM ")
    ]
    assert from_lines, "lifeboat must declare a FROM"
    for line in from_lines:
        assert "@sha256:" in line, (
            f"lifeboat FROM is not digest-pinned: {line!r}. "
            "The root must be reproducible; pin with @sha256:<digest>."
        )


def test_lifeboat_is_minimal() -> None:
    """The lifeboat must not install packages or tools — expansion lives above it."""
    text = LIFEBOAT.read_text()
    # Strip comment lines so guidance text is not mistaken for instructions.
    code_lines = [
        line for line in text.splitlines() if line.strip() and not line.strip().startswith("#")
    ]
    for line in code_lines:
        assert not _FORBIDDEN_INSTALL_RE.search(line), (
            f"lifeboat must stay minimal, found an install directive: {line!r}. "
            "Add tooling in the base images that build on the lifeboat, not here."
        )


@pytest.mark.parametrize("rel_path", _LIFEBOAT_CONSUMERS)
def test_base_builds_on_lifeboat(rel_path: str) -> None:
    """Bases that carry a lifeboat must FROM achaean-lifeboat, not a raw distro."""
    dockerfile = REPO_ROOT / rel_path
    assert dockerfile.exists(), f"{rel_path} is missing"
    text = dockerfile.read_text()
    assert "FROM achaean-lifeboat" in text, (
        f"{rel_path} must build on the shared lifeboat root "
        "(FROM achaean-lifeboat) so every ship carries a lifeboat."
    )
