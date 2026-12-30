# IC15 — operational evidence-driven reassessment

**Camera-ready extension for MODELSWARD 2027, reviewer R1.1.** This is new
implementation work, not part of the IC14 manuscript baseline or the RC01
reproduction claims. Preserve the original reports.

## Operational behavior

A native AAS admission establishes a committed snapshot and repository version.
An operator changes the server-side evidence via the existing evidence-context
endpoint. The coordinator serializes the operation with native changes, validates
and persists the proposed evidence, reads it back, and synchronously invokes
`MultiContractAutomationManager.qualify_committed`. This evaluates the committed
snapshot using the same full contract-qualification evaluator as admission.
It does not invoke `submit`, compare-and-commit, or an incremental SHACL engine.

The D3 context response identifies the repository version and normalized evidence
content fingerprint, returns the full current qualification, contract verdicts and selected-instance verdicts,
and indicates the source and trigger. An unresolved contract exposes U for its selected instances, not stale V values or a vacuously valid empty diagnostic set. This fingerprint is **not** a monotonic
revision, evidence authentication, or an independent claim of factual correctness;
restoring identical evidence yields the same content identifier. The UI sends it
with the repository version to reject edits based on outdated evidence. The
fingerprint precondition is optional for backward-compatible clients.

The context GET re-evaluates the current qualified snapshot (rather than
returning an old admission verdict), so out-of-band evidence changes are observed
when the context is read. There is no background watcher, persistent verdict
cache, selective evidence-driven execution, new SAFSL policy or grammar change.
The implemented trigger is the synchronous evidence-update operation. The
existing LP-01 data-change policy remains unchanged.

The process-sim host bridge exposes GET/POST `/api/governance/context`;
the standalone local FastAPI service exposes GET/POST
`/api/v1/governance/context`. The latter, like the embedded service, is for a
trusted local operator; do not expose it directly to the public internet.
Both return a context-specific qualification, not an admission decision.
Missing evidence can yield U before SHACL execution, so "full" means that all
enabled contracts are qualified, not necessarily that all SHACL shapes execute.

A coherent previously committed snapshot can now be recovered even when its
current evidence is insufficient. New admissions and initial adoption still
require qualified candidates; incomplete or inconsistent persisted state and
pending commits continue to block recovery. A newly recovered snapshot is
qualified when the context is read. The qualification endpoint must not return
stale V results upon an engine or repository read error.

## Experiment

Admit a valid asset/product pair. Withdraw only Product Catalog completeness,
read the D3 context, restore completeness, and read it again – without any
native change submission after the initial admission. Expect V -> U -> V and
unchanged native documents, RDF triples, repository version and admission
history. Independent SHACL execution confirms graph conformance. The synthetic
test also covers identity and applicability withdrawal, obsolete evidence
context writes, provider readback failure, evaluation errors, and the HTTP routes.

Run from `selira_artifact` with dependencies in `pyproject.toml` and
`evaluation/requirements-experiment.txt` installed:

```sh
python -m pytest -q tests/test_ic15_operational_evidence_reassessment.py
```

With the host repository and ONTO:NEXUS native AAS fixtures available and
`aas-core3.1` / `requests` installed, run the real TEP NEXUS native lifting
test and existing recovery/REST tests as well (POSIX example):

```sh
PYTHONPATH=.. python -m pytest -q tests/test_ic12_aas_governance.py tests/test_ic12_aas_rest.py tests/test_ic12_operational_client.py
```

These tests use an in-memory repository. The opt-in existing live adoption
test now also exercises IC15 through the real file-backed provider and GraphDB,
checking preservation of the commit token, version, native documents and RDF
during withdrawal and restoration. Only run it on a fresh, empty and dedicated
`SELIRA_TEST` repository (never production):

```sh
SELIRA_TEST_GRAPHDB_ENDPOINT=http://127.0.0.1:7200/repositories/SELIRA_TEST PYTHONPATH=.. python -m pytest -q tests/test_ic12_live_adoption.py
```

The live test remains separate from the local regression results.

## Local verification record — 2026-12-30

On the camera-ready working copy based on main commit
`6c6d1386552633470ef93db5f46135f000f5140c`:

| Executed test | Observed result |
| --- | --- |
| IC15 synthetic and HTTP bridge tests plus the real TEP NEXUS native AAS test (final instance-verdict implementation) | 9 passed |
| Earlier targeted run of initial IC15, IC10 manager tests and IC14 evidence-change tests | 20 passed |
| Earlier native IC15, all four restart-recovery cases, and version-guarded context update | 6 passed |
| Frontend production build (TypeScript check and Vite) | passed |
| Opt-in live adoption test | skipped: no dedicated GraphDB test endpoint configured |

These are overlapping targeted runs, **not** a count of distinct tests or a
complete scientific reproduction. In the final native in-memory experiment,
all 38 selected SC-01 instances were V initially, U after Product Catalog
completeness withdrawal, and V after restoration. The tests asserted unchanged
native documents, graph triples, version and admission history at withdrawal
and restoration; independent SHACL validation of the unchanged graph conformed.
Actual GraphDB-backed evidence remains to be collected.

Local verification environment: Python 3.12.16; RDFLib 7.6.0; pySHACL 0.31.0;
Lark 1.3.1; pytest 9.2.0; aas-core3.1 1.0.0; FastAPI 0.141.1; Pydantic
2.13.4; HTTPX 0.28.1. The pytest runs emitted dependency deprecation warnings;
the build emitted npm/package warnings, but no build errors. These versions
describe this rerun, not the original paper's experiment environment.
