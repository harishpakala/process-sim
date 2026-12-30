"""Full-validation multi-contract coordinator for local RDF snapshots.

Uses existing SAFSL compilation and versioned store. No incremental SHACL,
remote transactions, or independent authentication of caller attestations.
"""
import json
from pathlib import Path
from threading import RLock

from rdflib import Graph, RDF, URIRef
from rdflib.namespace import SH
from pyshacl import validate
from .reassessment.selective import compare
from .contract_registry import load_registry
from .repository import VersionedRepository
from .policy_executor import PolicyExecutor
from selira.compiler.shacl import compile_contract
from selira.formal.identifier_comparison import compare_fields
from selira.runtime.admission import VersionedGraphStore, Verdict


class MultiContractAutomationManager:
    def __init__(self, artifacts, *, policy_paths=None, policy_executor=None,
                 store: VersionedRepository | None = None):
        self._policy_executor = policy_executor
        if policy_paths is not None and policy_executor is not None:
            raise ValueError("Choose registry or explicit policy paths")
        self._policy_paths = tuple(map(Path, policy_paths)) if policy_paths is not None else None
        if self._policy_paths is not None and len(self._policy_paths) != 2:
            raise ValueError("Expected impact and selection policy paths")
        self._contracts = {}
        self.store = VersionedGraphStore() if store is None else store
        self._lock = RLock()
        self.history = []
        self._last_observed_version = None
        for source_path, binding_path in artifacts:
            bindings = json.loads(Path(binding_path).read_text(encoding="utf-8"))
            ttl, manifest = compile_contract(Path(source_path).read_text(encoding="utf-8"), bindings)
            entry, = manifest["contracts"]
            key = entry["shape"]
            if key in self._contracts:
                raise ValueError("Duplicate contract shape")
            shapes = Graph().parse(data=ttl, format="turtle")
            shape = URIRef(key)
            fp = URIRef(entry["focus_predicate"])
            if (shape, SH.targetSubjectsOf, fp) not in shapes:
                raise ValueError("Only predicate-targeted integrity contracts supported")
            if entry.get("kind") == "standalone_match":
                if entry["requires_complete"] != [entry["focus_template_id"]]:
                    raise ValueError("Standalone matches require one complete Submodel")
            else:
                target = bindings["templates"][entry["catalog_template_id"]]
                if not target.get("lexical_match") or target.get("match_by_predicate"):
                    raise ValueError("Only lexical, class-targeted lookup supported")
            self._contracts[key] = (entry, ttl)
        if not self._contracts:
            raise ValueError("At least one contract required")

    @classmethod
    def from_directory(cls, directory, *, policy_paths=None, store=None):
        directory = Path(directory)
        if (directory / "registry" / "contract_registry.json").exists():
            entries = load_registry(directory)
            if policy_paths is not None:
                raise ValueError("Registry configuration replaces explicit policy paths")
            return cls([(directory / e["specification"], directory / e["binding"])
                        for e in entries if e["kind"] == "SC" and e["enabled"]],
                       policy_executor=PolicyExecutor(directory), store=store)
        return cls([(p, directory / "bindings" / (p.stem + ".json"))
                    for p in sorted((directory / "contracts").glob("*.safsl"))
                    if (directory / "bindings" / (p.stem + ".json")).is_file()],
                   policy_paths=policy_paths, store=store)

    def _evaluate(self, graph, entry, ttl, evidence, identity, applicability):
        fp = URIRef(entry["focus_predicate"])
        if entry.get("kind") == "standalone_match":
            return self._evaluate_standalone(graph, entry, ttl, evidence,
                                             identity, applicability)
        tp = URIRef(entry["catalog_predicate"])
        tc = URIRef(entry["catalog_class"])
        focus = set(graph.subjects(fp, None))
        targets = set(graph.subjects(RDF.type, tc))
        result = {"id": entry["id"], "focus_count": len(focus),
                  "target_count": len(targets), "violations": [], "equivalent": None}
        def finish(verdict, reason):
            return dict(result, verdict=verdict.value, reason=reason)
        if not identity or not applicability or not set(entry["requires_complete"]) <= evidence:
            return finish(Verdict.U, "Required snapshot attestations missing")
        index = {}
        for nodes, predicate in ((focus, fp), (targets, tp)):
            for node in nodes:
                values = set(graph.objects(node, predicate))
                if len(values) != 1 or not str(next(iter(values), "")).strip():
                    return finish(Verdict.U, "Projection requires one nonempty identifier term")
                if predicate == tp:
                    index.setdefault(str(next(iter(values))), set()).add(node)
        if not focus:
            return finish(Verdict.NA, "Confirmed empty predicate-selected population")
        expected = {str(n) for n in focus
                    if len(index.get(str(next(graph.objects(n, fp))), set())) != 1}
        conforms, report, _ = validate(graph, shacl_graph=Graph().parse(data=ttl, format="turtle"),
                                       inference="none", advanced=False, abort_on_first=False)
        actual = {str(n) for n in report.objects(None, SH.focusNode)}
        result["violations"] = sorted(actual)
        result["equivalent"] = actual == expected and bool(conforms) == (not expected)
        if not result["equivalent"]:
            return finish(Verdict.U, "Reference and SHACL disagreement")
        return finish(Verdict.V if conforms else Verdict.F,
                      "Integrity satisfied" if conforms else "Integrity violated")

    def _evaluate_standalone(self, graph, entry, ttl, evidence, identity, applicability):
        focus = set(graph.subjects(URIRef(entry["focus_predicate"]), None))
        result = {"id": entry["id"], "focus_count": len(focus),
                  "target_count": 0, "violations": [], "equivalent": None}

        def finish(verdict, reason):
            return dict(result, verdict=verdict.value, reason=reason)

        if not identity or not applicability or not set(entry["requires_complete"]) <= evidence:
            return finish(Verdict.U, "Required snapshot attestations missing")
        if not focus:
            return finish(Verdict.NA, "Confirmed empty predicate-selected population")
        policy = entry["comparison_policy"]
        if policy["kind"] not in ("normalized_asset_identifier", "lexical_equality"):
            return finish(Verdict.U, "Unsupported identifier comparison policy")
        left = URIRef(entry["left_predicate"])
        right = URIRef(entry["right_predicate"])
        expected = set()
        for node in focus:
            local = set(graph.objects(node, left))
            asset = set(graph.objects(node, right))
            valid = False
            if len(local) == len(asset) == 1:
                try:
                    valid = compare_fields(str(next(iter(local))),
                                               str(next(iter(asset))), policy)
                except ValueError:
                    pass
            if not valid:
                expected.add(str(node))
        conforms, report, _ = validate(graph, shacl_graph=Graph().parse(data=ttl, format="turtle"),
                                       inference="none", advanced=False, abort_on_first=False)
        actual = {str(n) for n in report.objects(None, SH.focusNode)}
        result["violations"] = sorted(actual)
        result["equivalent"] = actual == expected and bool(conforms) == (not expected)
        if not result["equivalent"]:
            return finish(Verdict.U, "Reference and SHACL disagreement")
        return finish(Verdict.V if conforms else Verdict.F,
                      "Integrity satisfied" if conforms else "Integrity violated")

    def _evaluate_contracts(self, graph, evidence_complete, identity, applicability):
        """Use the same full qualification engine for admission and reassessment."""
        evidence = set(evidence_complete)
        outcomes = {}
        for key, (entry, ttl) in self._contracts.items():
            try:
                outcomes[key] = self._evaluate(graph, entry, ttl, evidence, identity, applicability)
            except Exception as exc:
                outcomes[key] = {"id": entry["id"], "verdict": "U",
                                 "reason": f"Validation error: {exc}"}
        return outcomes

    def qualify_committed(self, *, expected_version, evidence_complete=(),
                          identity_normalized=False, applicability_confirmed=False):
        """Fully qualify the admitted snapshot without admission or persistence.

        The caller owns the evidence context and serializes evidence/graph changes.
        No cached admission verdict or logical selective result is reused.
        """
        with self._lock:
            graph, version = self.store.snapshot()
            if type(expected_version) is not int or expected_version != version or version <= 0:
                raise ValueError("No matching committed repository version")
            outcomes = self._evaluate_contracts(
                graph, evidence_complete, identity_normalized, applicability_confirmed)
            # Expose selected-instance verdicts as well as contract aggregates.
            # On unresolved qualification, do not infer valid instances from an
            # empty diagnostic set. For justified outcomes, the evaluator has
            # already checked exact reference/SHACL violation-set equality.
            for key, result in outcomes.items():
                entry, _ = self._contracts[key]
                focus = sorted({str(n) for n in graph.subjects(
                    URIRef(entry["focus_predicate"]), None)})
                violations = set(result.get("violations", ()))
                justified = result["verdict"] in ("V", "F") and result.get("equivalent") is True
                result["instances"] = [
                    {"focus": node, "verdict": ("F" if node in violations else "V")
                     if justified else "U"} for node in focus]
            values = {r["verdict"] for r in outcomes.values()}
            if "F" in values:
                verdict, reason = "F", "At least one contract violated"
            elif "U" in values:
                verdict, reason = "U", "At least one contract unresolved"
            elif values == {"NA"}:
                verdict, reason = "NA", "All contract populations empty"
            else:
                verdict, reason = "V", "Committed snapshot qualified"
            return {"version": version, "verdict": verdict, "reason": reason,
                    "contracts": list(outcomes.values()), "mode": "full"}

    def submit(self, candidate, *, expected_version, evidence_complete=(),
               identity_normalized=False, applicability_confirmed=False,
               coverage_attested=False, policy_unchanged=False, authority_unchanged=False,
               native_state=None, request_context=None):
        with self._lock:
            try:
                current, version = self.store.snapshot()
            except Exception as exc:
                record = {"from_version": self._last_observed_version,
                          "version": self._last_observed_version, "verdict": "U",
                          "reason": f"Repository read unresolved: {type(exc).__name__}",
                          "committed": False, "contracts": {}, "reassessment": None}
                self.history.append(record)
                return record
            self._last_observed_version = version
            reassessment = None
            proposed = Graph()
            proposed += candidate
            outcomes = {}
            committed = False
            new_version = version
            if version != expected_version:
                verdict, reason = Verdict.U, "Stale snapshot version"
            else:
                outcomes = self._evaluate_contracts(
                    proposed, evidence_complete, identity_normalized, applicability_confirmed)
                values = {r["verdict"] for r in outcomes.values()}
                if version > 0 and "U" not in values:
                    try:
                        reassessment = compare(current, proposed, self._contracts,
                                               coverage_attested=coverage_attested,
                                               policy_unchanged=policy_unchanged,
                                               authority_unchanged=authority_unchanged,
                                               policy_paths=self._policy_paths,
                                               policy_executor=self._policy_executor)
                        if not reassessment["equivalent"]:
                            values.add("U")
                    except Exception:
                        values.add("U")
                if "F" in values:
                    verdict, reason = Verdict.F, "At least one contract violated"
                elif "U" in values:
                    verdict, reason = Verdict.U, "At least one contract unresolved"
                elif values == {"NA"}:
                    verdict, reason = Verdict.NA, "All contract populations empty"
                else:
                    try:
                        if native_state is None:
                            committed, new_version = self.store.compare_and_commit(version, proposed)
                        else:
                            documents, parts = native_state
                            if request_context is not None:
                                source, message_id, fingerprint, make_response = request_context
                                self.store.set_request_context(source, message_id, fingerprint,
                                                               make_response(outcomes, version + 1))
                            try:
                                committed, new_version = self.store.compare_and_commit_native(
                                    version, proposed, documents, parts)
                            finally:
                                if request_context is not None:
                                    self.store.clear_request_context()
                        verdict, reason = ((Verdict.V, "Validated and committed") if committed
                                           else (Verdict.U, "Concurrent update; revalidate"))
                    except Exception as exc:
                        committed = False
                        new_version = version
                        verdict, reason = Verdict.U, f"Persistence unresolved: {type(exc).__name__}"

            record = {"from_version": version, "version": new_version, "verdict": verdict.value,
                      "reason": reason, "committed": committed, "contracts": outcomes, "reassessment": reassessment}
            self._last_observed_version = new_version
            self.history.append(record)
            return record
