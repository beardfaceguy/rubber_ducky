# Install the protocol from the company repository

Status: Accepted
Date: 2026-11-30
Deciders: Patrick Clawson
Consulted: None recorded.
Informed: None recorded.
Spec: https://linear.app/meetalix/issue/INFRA-244
Supersedes: None.
Superseded by: None.

## Context

`meetalix/rubber_ducky` is private. Development and tests need the protocol from the same checkout. An external Git install must work without that checkout.
A commit cannot name its own future SHA. The MIT license does not grant repository access.
How should the application and an authorized external consumer resolve the same protocol source?

## Decision drivers

- Keep production work in the company repository. Do not create a public mirror or assume new access grants.
- Give outside installers reproducible source coordinates and developers a same-tree test path.

## Decision

We will keep the standalone distribution under `packages/rubber-ducky-protocol/` (proposed) in `meetalix/rubber_ducky`.
External installers will use the full immutable Git commit and that installable subdirectory.
Patrick confirmed that dbunk development and CI may require authenticated read access to `meetalix/rubber_ducky`. Anonymous installation is not required.
Installers must supply credentials outside the requirement string.
The application will declare a direct Git dependency on an earlier, reachable package commit. Its uv workspace source and lockfile will select the local member for development.
Land the package-containing commit before setting the published application dependency. Do not maintain two implementations during the transition.
Before tagging a package-changing revision, advance the published dependency to the intended reachable package commit. This decision requests no tag or index publication.

## Alternatives

- A local-only path fails outside the checkout. A branch or version label cannot identify exact source bytes.
- A public Git mirror or index release changes distribution policy. Neither is authorized.
- A separate repository adds another development and release boundary without solving private access.

## Consequences

A clean install requires authorized repository access even when the consumer repository is public. The package and application source SHAs can legitimately differ.
This decision does not grant access, select a credential system or guarantee anonymous installation. The release channel and version scheme remain deferred.

## Confirmation

1. In an empty environment outside the checkout, install the package by full Git SHA and subdirectory. Inspect its distribution metadata and import both modules without the application.
2. In another empty environment, install the application by its own full Git SHA. Check the resolved package's Git commit and subdirectory.
3. Run `uv sync --locked` and `uv run --locked pytest` in the company checkout. Verify the imported protocol path belongs to this checkout.
4. Verify the external-install path under the intended consumer access conditions. A maintainer's authenticated install does not establish dbunk CI access.

## Anchors

_Anchors:_ `src/rubber_ducky/core/models.py::ReviewResponse`, `src/rubber_ducky/core/lifecycle.py::replay_review` (standalone import probes). Application metadata: `pyproject.toml`, `uv.lock`, `LICENSE`.

## Revisit when

Revisit if dbunk needs anonymous installs, cannot use authorized Git access, or requests a distribution channel other than company Git.

## Open questions

Depends on `2026-11-30-extract-company-review-protocol`. The access policy is settled. A clean install under the intended CI identity remains a delivery check, not an ADR blocker.
