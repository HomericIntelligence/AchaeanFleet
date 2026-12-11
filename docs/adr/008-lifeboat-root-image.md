# ADR-008: Shared Lifeboat Root Image for Bounded Agent Guests

**Status:** Accepted
**Date:** 2026-12-11
**Issue:** [#839 — feat(bases): add minimal achaean-lifeboat root image](
https://github.com/HomericIntelligence/AchaeanFleet/issues/839)

---

## Context

AchaeanFleet builds long-running "ships of the line": persistent agent vessels
that run for the life of the mesh, are fronted by Caddy, and are driven by the
Agamemnon coordinator.

Hephaestus also needs a different container shape: a **bounded, one-shot
"lifeboat"** for the isolation lane. Each implementation command runs inside a
single container that is created, deadline-killed, and proven free of descendant
processes before its result is frozen. That guest must be minimal and
digest-pinned so the isolation contract can bind it, and it must be runnable
with an arbitrary harness staged from the host.

Before this change there was no shared minimal root. Every fleet image carried
its own full Debian base, so a bounded guest had no canonical, reproducible
foundation to build on, and each adapter maintained a private guest image.

## Decision

**Add `achaean-lifeboat` as a minimal, digest-pinned Debian root that the
AchaeanFleet bases build on, so ships of the line carry a lifeboat. The node
and minimal bases migrate in this change; the python base follows.**

Key decisions:

### 1. The lifeboat is the shared root

`bases/Dockerfile.lifeboat` is a digest-pinned `debian:bookworm-slim` with no
agent tools, no entrypoint credentials, no health check, and a non-root default
user. The node and minimal bases (`achaean-base-node`, `achaean-base-minimal`)
build on top of it and add their runtime and tooling. The python base keeps a
direct Debian pin until its runtime is re-provisioned (see Neutral
consequences). Vessels are unchanged; they still build from a base.

### 2. Expansion lives above the root

The lifeboat stays minimal. Tooling, users, and entrypoints are added by the
bases and vessels that build on it, never by the root. This keeps the guest
surface small for the bounded isolation lane and keeps the fleet images
consistent.

### 3. The host harness is staged, not baked in

For the bounded isolation lane the harness binary is staged into the guest from
the host at run time and supplied via `--entrypoint`. The lifeboat provides only
the runtime (glibc and the Debian base), so one root can serve many harnesses.

### 4. Internal bases are referenced by tag

The bases reference `achaean-lifeboat:latest` by tag rather than an external
digest, because the lifeboat is built inside the same pipeline from a
digest-pinned root. The CI digest-pin check exempts internal `achaean-*`
references while still requiring external bases to be digest-pinned.

## Consequences

### Positive

- Fleet images built on the migrated bases carry a lifeboat, so the bounded
  isolation lane has a canonical, reproducible guest root. The python base
  joins when its migration lands.
- One minimal root replaces per-adapter private guest images.
- The lifeboat is digest-pinned, so the guest foundation is reproducible.

### Negative

- The bases now depend on the lifeboat, adding a build step before them.
- The node base provisions its `agent` user with `useradd` instead of renaming
  the `node` user that `node:26-slim` used to ship.

### Neutral

- The Python base is not migrated onto the lifeboat in this change; its runtime
  re-provisioning is tracked separately. AchaeanFleet's ADR sequence is local
  and may be reconciled with the Odysseus ecosystem ADR index later.

## References

- Issue #839 — add minimal `achaean-lifeboat` root image.
- `bases/Dockerfile.lifeboat` — the shared root.
- Hephaestus Codex isolation lane — the bounded one-shot guest consumer.
