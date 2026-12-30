"""Opt-in adoption test. Only use an empty dedicated SELIRA_TEST repository."""
import json
import os
from urllib.parse import urlsplit

import pytest

ENDPOINT = os.getenv("SELIRA_TEST_GRAPHDB_ENDPOINT")
pytestmark = pytest.mark.skipif(not ENDPOINT, reason="Live GraphDB endpoint not configured")


def test_ic12_live_adoption(tmp_path):
    import requests
    from rdflib import Graph
    from semantic.config import TARGETS
    from semantic.ontoutils import compute_uri
    from selira.runtime.semantic_lifting import SemanticLiftingAdapter
    from selira.runtime.graphdb_repository import GraphDBRepository, rdf11_triples
    from selira.runtime.governance_server import build_service
    from fastapi.testclient import TestClient

    endpoint = ENDPOINT.rstrip("/")
    parsed = urlsplit(endpoint)
    assert parsed.scheme in ("http", "https") and parsed.path == "/repositories/SELIRA_TEST"
    assert not parsed.query and not parsed.fragment
    def query(q):
        r = requests.post(endpoint, data={"query": q, "infer": "false"},
                          headers={"Accept": "application/sparql-results+json"}, timeout=60)
        r.raise_for_status()
        return r.json()
    def update(q):
        r = requests.post(endpoint + "/statements", data=q.encode("utf-8"),
                          headers={"Content-Type": "application/sparql-update"}, timeout=60)
        r.raise_for_status()
    assert not query("ASK { { GRAPH ?g { ?s ?p ?o } } UNION { ?s ?p ?o } }")["boolean"]
    registrations = [(json.loads(i.read_text(encoding="utf-8")),
                      SemanticLiftingAdapter(d, json.loads(t.read_text(encoding="utf-8"))))
                     for d,t,i in TARGETS if d in ("assetinventory", "productcatalog")]
    parts = {str(compute_uri(d["id"])): a.lift_instance(d) for d,a in registrations}
    docs = {d["id"]: d for d,a in registrations}
    for key, graph in parts.items():
        update("INSERT DATA { GRAPH <" + key + "> { " +
               " ".join(f"{s.n3()} {p.n3()} {o.n3()} ." for s,p,o in graph) + " } }")
    update('INSERT DATA { GRAPH <urn:selira:test:unrelated> { <urn:s> <urn:p> "sentinel" } }')
    journal = tmp_path / "adoption.sqlite"
    evidence = tmp_path / "evidence.json"
    def flags(complete):
        evidence.write_text(json.dumps(dict(evidence_complete=[a.template_id for _,a in registrations] if complete else [],
                            identity_normalized=complete, applicability_confirmed=complete)), encoding="utf-8")
    store = GraphDBRepository(endpoint, list(parts), native_mode=True)
    assert store.inspect_adoption(parts)["eligible"]
    key = next(iter(parts))
    update(f'INSERT DATA {{ GRAPH <{key}> {{ <urn:unexpected> <urn:p> "extra" }} }}')
    assert not store.inspect_adoption(parts)["eligible"]
    update(f'DELETE DATA {{ GRAPH <{key}> {{ <urn:unexpected> <urn:p> "extra" }} }}')
    flags(False)
    with pytest.raises(ValueError, match="Adoption not qualified"):
        build_service(endpoint, journal, mode="adopt", evidence_file=evidence)
    assert store.inspect_adoption(parts)["eligible"]
    flags(True)
    # Simulate loss of the adoption response after the server completed it.
    from selira.runtime.graphdb_repository import RepositoryUncertain
    class LostResponse:
        def post(self, url, **kwargs):
            response = requests.post(url, **kwargs)
            if url.endswith("/statements"):
                response.raise_for_status()
                raise RuntimeError("Simulated lost adoption response")
            return response
    interrupted = GraphDBRepository(endpoint, list(parts), native_mode=True,
                                    journal_path=journal, session=LostResponse())
    with pytest.raises(RepositoryUncertain, match="Adoption outcome unresolved"):
        interrupted.adopt_qualified(docs, parts)
    assert interrupted.pending_commit()[1] == -1
    interrupted._journal.close()
    with pytest.raises(RuntimeError, match="reconciliation"):
        build_service(endpoint, journal, mode="recover", evidence_file=evidence)
    with pytest.raises(RepositoryUncertain):
        build_service(endpoint, journal, mode="reconcile", evidence_file=evidence)
    assert build_service(endpoint, journal, mode="reconcile", evidence_file=evidence,
                         remote_quiescent=True) == {"status": "COMMITTED"}
    app = build_service(endpoint, journal, mode="recover", evidence_file=evidence)
    # IC15: evidence-only update through the real file-backed provider and
    # GraphDB-backed operational service. The commit token must also stay fixed.
    committed_before = store.native_snapshot()
    with TestClient(app) as client:
        assert client.get("/api/v1/health").json() == {"status": "ok", "version": 1}
        context_path = "/api/v1/governance/context"
        initial = client.get(context_path).json()
        assert initial["qualification"]["verdict"] == "V"
        full_flags = {k: initial[k] for k in ("evidence_complete", "identity_normalized",
                                               "applicability_confirmed")}
        product_scope = next(a.template_id for _, a in registrations if a.domain == "productcatalog")
        reduced = {**full_flags, "evidence_complete": [
            scope for scope in full_flags["evidence_complete"] if scope != product_scope]}
        changed = client.post(context_path, json={**reduced, "expected_version": 1,
                              "expected_evidence_context_id": initial["evidence_context_id"]})
        assert changed.status_code == 200 and changed.json()["qualification"]["verdict"] == "U"
        assert client.get(context_path).json()["qualification"]["verdict"] == "U"
        middle = store.native_snapshot()
        assert middle[0] == committed_before[0] and middle[2:] == committed_before[2:]
        assert set(middle[1]) == set(committed_before[1])
        assert all(rdf11_triples(middle[1][k]) == rdf11_triples(committed_before[1][k])
                   for k in middle[1])
        restored = client.post(context_path, json={**full_flags, "expected_version": 1,
                               "expected_evidence_context_id": changed.json()["evidence_context_id"]})
        assert restored.status_code == 200 and restored.json()["qualification"]["verdict"] == "V"
        assert client.get(context_path).json()["qualification"]["verdict"] == "V"
    saved, actual, version, token = store.native_snapshot()
    assert (version, token) == committed_before[2:]
    assert saved == docs and version == 1 and token
    assert all(rdf11_triples(actual[k]) == rdf11_triples(parts[k]) for k in parts)
    assert query('ASK { GRAPH <urn:selira:test:unrelated> { <urn:s> <urn:p> "sentinel" } }')["boolean"]
    assert not store.inspect_adoption(parts)["eligible"]
    recovered = build_service(endpoint, journal, mode="recover", evidence_file=evidence)
    with TestClient(recovered) as client:
        assert client.get("/api/v1/health").json() == {"status": "ok", "version": 1}
    assert store.native_snapshot()[2:] == (version, token)
