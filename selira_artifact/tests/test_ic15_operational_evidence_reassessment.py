"""IC15: committed information is requalified without a new submission.

The small fixtures use the existing SC-01 compiler/evaluator with deterministic
synthetic lifting adapters. Real ONTO:NEXUS and GraphDB integration is separate.
"""
from copy import deepcopy
from pathlib import Path

import pytest
from rdflib import Graph, Literal, Namespace, RDF
from pyshacl import validate

from selira.runtime.aas_governance import AASGovernance
from selira.runtime.automation_manager import MultiContractAutomationManager

ROOT = Path(__file__).resolve().parents[1]
A = Namespace("https://example.org/assetinventory/")
P = Namespace("https://example.org/productcatalog/")
N = Namespace("urn:ic15:")


class SyntheticAdapter:
    def __init__(self, template_id, domain, graph):
        self.template_id = template_id
        self.domain = domain
        self.template_document = {"id": template_id}
        self._graph = graph

    def lift_instance(self, document):
        return Graph() + self._graph


class EvidenceProvider:
    def __init__(self, flags):
        self.flags = deepcopy(flags)

    def __call__(self, current, candidate):
        return deepcopy(self.flags)

    def update(self, flags):
        self.flags = deepcopy(flags)


@pytest.fixture
def operational_service():
    manager = MultiContractAutomationManager([
        (ROOT / "contracts/SC-01.safsl", ROOT / "bindings/SC-01.json")])
    entry, ttl = next(iter(manager._contracts.values()))
    assets = Graph()
    assets.add((N.asset, RDF.type, A.Asset))
    assets.add((N.asset, A.hasProductIdentifier, Literal("p")))
    catalog = Graph()
    catalog.add((N.product, RDF.type, P.Product))
    catalog.add((N.product, P.hasProductIdentifier, Literal("p")))
    registrations = [
        ({"id": "urn:ic15:assets"}, SyntheticAdapter(
            entry["focus_template_id"], "assetinventory", assets)),
        ({"id": "urn:ic15:products"}, SyntheticAdapter(
            entry["catalog_template_id"], "productcatalog", catalog)),
    ]
    flags = {"evidence_complete": sorted(entry["requires_complete"]),
             "identity_normalized": True, "applicability_confirmed": True}
    provider = EvidenceProvider(flags)
    service = AASGovernance(manager, registrations, {}, evidence_provider=provider)
    return service, provider, entry, ttl, flags


def forbid_commit(*args, **kwargs):
    pytest.fail("Evidence-only qualification must not submit or commit information")


def assert_unchanged(service, before, original_history):
    docs, graph, version = service.snapshot()
    assert docs == before[0] and set(graph) == set(before[1]) and version == before[2]
    assert service._manager.history == original_history


@pytest.mark.parametrize("withdrawal", ["catalog", "identity", "applicability"])
def test_ic15_operational_evidence_withdrawal_and_restoration(
        operational_service, monkeypatch, withdrawal):
    service, provider, entry, ttl, flags = operational_service
    before = service.snapshot()
    history = deepcopy(service._manager.history)
    assert before[2] == 1
    monkeypatch.setattr(service._manager, "submit", forbid_commit)
    monkeypatch.setattr(service._manager.store, "compare_and_commit", forbid_commit)

    original = service.qualification_context()
    assert original["qualification"]["verdict"] == "V"
    assert original["qualification"]["contracts"][0]["instances"] == [{"focus": str(N.asset), "verdict": "V"}]
    reduced = deepcopy(flags)
    if withdrawal == "catalog":
        reduced["evidence_complete"].remove(entry["catalog_template_id"])
    elif withdrawal == "identity":
        reduced["identity_normalized"] = False
    else:
        reduced["applicability_confirmed"] = False
    changed = service.update_qualification_context(
        reduced, expected_version=before[2],
        expected_evidence_context_id=original["evidence_context_id"])
    assert changed["qualification"]["trigger"] == "evidence_update"
    assert changed["qualification"]["mode"] == "full"
    assert changed["qualification"]["verdict"] == "U"
    assert {r["id"]: r["verdict"] for r in changed["qualification"]["contracts"]} == {"SC_01": "U"}
    assert changed["qualification"]["contracts"][0]["instances"] == [{"focus": str(N.asset), "verdict": "U"}]
    assert changed["version"] == changed["qualification"]["version"] == before[2]
    assert changed["evidence_context_id"] != original["evidence_context_id"]
    assert service.qualification_context()["qualification"]["verdict"] == "U"
    assert_unchanged(service, before, history)

    restored = service.update_qualification_context(
        flags, expected_version=before[2],
        expected_evidence_context_id=changed["evidence_context_id"])
    assert restored["qualification"]["verdict"] == "V"
    assert restored["qualification"]["contracts"][0]["instances"] == [{"focus": str(N.asset), "verdict": "V"}]
    assert restored["evidence_context_id"] == original["evidence_context_id"]
    assert restored["version"] == before[2]
    assert_unchanged(service, before, history)
    # Independent SHACL check of the unchanged committed graph. Qualification
    # with missing attestations need not execute SHACL itself.
    conforms, _, _ = validate(before[1], shacl_graph=Graph().parse(data=ttl, format="turtle"),
                             inference="none", advanced=False, abort_on_first=False)
    assert conforms


def test_ic15_evidence_read_refresh_and_stale_update(operational_service):
    service, provider, entry, _, flags = operational_service
    first = service.qualification_context()
    reduced = deepcopy(flags)
    reduced["evidence_complete"].remove(entry["catalog_template_id"])
    provider.update(reduced)
    current = service.qualification_context()
    assert current["qualification"]["verdict"] == "U"
    assert current["version"] == first["version"]
    assert current["evidence_context_id"] != first["evidence_context_id"]
    with pytest.raises(ValueError, match="Stale evidence context"):
        service.update_qualification_context(flags, expected_version=first["version"],
                                            expected_evidence_context_id=first["evidence_context_id"])
    with pytest.raises(ValueError, match="Stale repository version"):
        service.update_qualification_context(flags, expected_version=0)
    assert provider.flags == reduced
    assert service.qualification_context()["qualification"]["verdict"] == "U"


def test_ic15_failed_evaluation_never_reuses_previous_valid_verdict(
        operational_service, monkeypatch):
    service, provider, entry, _, flags = operational_service
    before = service.snapshot()
    history = deepcopy(service._manager.history)
    assert service.qualification_context()["qualification"]["verdict"] == "V"

    def fail(*args):
        raise RuntimeError("engine failed")
    monkeypatch.setattr(service._manager, "_evaluate", fail)
    result = service.update_qualification_context(flags, expected_version=before[2])
    assert result["qualification"]["verdict"] == "U"
    assert "Validation error" in result["qualification"]["contracts"][0]["reason"]
    assert service.qualification_context()["qualification"]["verdict"] == "U"
    assert_unchanged(service, before, history)


def test_ic15_unconfirmed_evidence_update_is_not_reported_as_success(
        operational_service, monkeypatch):
    service, provider, entry, _, flags = operational_service
    original = service.qualification_context()
    reduced = deepcopy(flags)
    reduced["identity_normalized"] = False
    monkeypatch.setattr(provider, "update", lambda payload: None)
    with pytest.raises(RuntimeError, match="not confirmed"):
        service.update_qualification_context(reduced, expected_version=original["version"])
    assert service.qualification_context()["qualification"]["verdict"] == "V"


def test_ic15_local_rest_context(operational_service):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from selira.runtime.governance_api import create_app

    service, provider, entry, _, flags = operational_service
    client = TestClient(create_app(aas_governance=service))
    path = "/api/v1/governance/context"
    before = service.snapshot()
    r = client.get(path)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    first = r.json()
    reduced = deepcopy(flags)
    reduced["evidence_complete"].remove(entry["catalog_template_id"])
    body = {**reduced, "expected_version": before[2],
            "expected_evidence_context_id": first["evidence_context_id"]}
    changed = client.post(path, json=body)
    assert changed.status_code == 200, changed.text
    assert changed.json()["qualification"]["verdict"] == "U"
    assert client.get(path).json()["qualification"]["verdict"] == "U"
    assert client.post(path, json=body).status_code == 422
    body = {**flags, "expected_version": before[2],
            "expected_evidence_context_id": changed.json()["evidence_context_id"]}
    restored = client.post(path, json=body)
    assert restored.status_code == 200 and restored.json()["qualification"]["verdict"] == "V"
    assert restored.json()["version"] == before[2]
    assert_unchanged(service, before, service._manager.history[:1])


def test_ic15_embedded_http_handler(operational_service):
    """Exercise the actual UI context route without opening a listening socket."""
    import importlib.util
    import io
    import json

    source = ROOT.parent / "src/process_sim/api/server.py"
    if not source.exists():
        pytest.skip("Optional process-sim host HTTP bridge is not present")
    spec = importlib.util.spec_from_file_location("ic15_host_api", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    service, _, entry, _, flags = operational_service

    def request(method, body=None):
        handler = object.__new__(module.Handler)
        handler.governance = service
        handler.path = "/api/governance/context"
        raw = json.dumps(body).encode() if body is not None else b""
        handler.headers = {"Content-Type": "application/json", "Content-Length": str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        output = []
        handler.send_json = lambda status, data: output.append((status, data))
        getattr(handler, "do_" + method)()
        return output[0]

    status, initial = request("GET")
    assert status == 200 and initial["qualification"]["verdict"] == "V"
    reduced = deepcopy(flags)
    reduced["evidence_complete"].remove(entry["catalog_template_id"])
    body = {**reduced, "expected_version": initial["version"],
            "expected_evidence_context_id": initial["evidence_context_id"]}
    status, changed = request("POST", body)
    assert status == 200 and changed["qualification"]["verdict"] == "U"
    assert request("GET")[1]["qualification"]["verdict"] == "U"
    assert request("POST", body)[0] == 422
    body = {**flags, "expected_version": initial["version"],
            "expected_evidence_context_id": changed["evidence_context_id"]}
    status, restored = request("POST", body)
    assert status == 200 and restored["qualification"]["verdict"] == "V"
    assert restored["version"] == initial["version"]
