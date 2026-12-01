from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest.mock import Mock, patch
import unittest

from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from pydantic import PrivateAttr

from core.rfc_cache import QueryCachedRetriever


class Retriever(BaseRetriever):
    fail_once: bool = False
    _calls: list[str] = PrivateAttr(default_factory=list)
    _lock: Lock = PrivateAttr(default_factory=Lock)
    _entered: Event = PrivateAttr(default_factory=Event)
    _release: Event = PrivateAttr(default_factory=Event)
    block: bool = False

    def _get_relevant_documents(self, query: str, *, run_manager) -> list[Document]:
        with self._lock:
            self._calls.append(query)
            fail, self.fail_once = self.fail_once, False
        self._entered.set()
        if self.block:
            self._release.wait(5)
        if fail:
            raise RuntimeError("temporary provider failure")
        return [Document(page_content="complete passage " + query, metadata={"source": "RFC.pdf", "page": 12, "nested": [1]})]


class RfcContextTests(unittest.TestCase):
    def test_concurrent_identical_queries_share_request_and_results_are_independent(self) -> None:
        delegate = Retriever(block=True)
        cached = QueryCachedRetriever(delegate=delegate)
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = [executor.submit(cached.invoke, "packet") for _ in range(8)]
            self.assertTrue(delegate._entered.wait(2))
            delegate._release.set()
            results = [future.result() for future in futures]
        self.assertEqual(delegate._calls, ["packet"])
        results[0][0].metadata["nested"].append(2)
        self.assertEqual(cached.invoke("packet")[0].metadata["nested"], [1])
        self.assertEqual(results[1][0].metadata["nested"], [1])

    def test_failures_are_retryable_and_lru_eviction_does_not_mix_queries(self) -> None:
        delegate = Retriever(fail_once=True)
        cached = QueryCachedRetriever(delegate=delegate, max_queries=1)
        with self.assertRaisesRegex(RuntimeError, "temporary"):
            cached.invoke("A")
        cached.invoke("A")
        cached.invoke("B")
        self.assertEqual(cached.invoke("A")[0].page_content, "complete passage A")
        self.assertEqual(delegate._calls, ["A", "A", "B", "A"])

    def test_warmup_only_serves_exact_queries_and_retries_after_failure(self) -> None:
        for fail_once in (False, True):
            with self.subTest(fail_once=fail_once):
                delegate = Retriever(block=True, fail_once=fail_once)
                cached = QueryCachedRetriever(delegate=delegate)
                with cached.warm_queries(["Packet Header", "Packet Header"]):
                    self.assertTrue(delegate._entered.wait(2))
                    delegate._release.set()
                    docs = cached.invoke("Packet Header")
                self.assertEqual(docs, Retriever().invoke("Packet Header"))
                self.assertEqual(cached.invoke("packet header"), Retriever().invoke("packet header"))
                self.assertEqual(delegate._calls, ["Packet Header"] * (1 + fail_once) + ["packet header"])


    def test_shared_generation_can_overlap_lookup_without_changing_either_prompt(self):
        from pipeline.peach_steps import datamodel_generation as generation

        group = {"id": "hello", "packet_types": ["Hello"], "rfc_queries": ["format of Hello"]}
        manifest = {"shared_models": [], "packet_groups": [group]}

        with TemporaryDirectory() as directory:
            root = Path(directory)
            def run(warm):
                delegate = Retriever(block=warm)
                retriever = QueryCachedRetriever(delegate=delegate) if warm else delegate
                pipeline = Mock(protocol_name="Demo", retriever=retriever)
                pipeline._custom_data_element_context.return_value = ""
                pipeline._reuse_existing_dsl_component.return_value = False
                prompts = []
                evidence = []
                validated = []

                def call(prompt, title, *, agent_graph):
                    prompts.append(prompt)
                    if title == "Step 2.2: Shared DSL Generation":
                        if warm:
                            self.assertTrue(delegate._entered.wait(3))
                            delegate._release.set()
                    else:
                        self.assertIn(root / "shared_model.py", validated)
                        evidence.extend(retriever.invoke("format of Hello"))
                        (root / "family_hello.py").write_text("from peach_dsl import *")

                pipeline.call_agent.side_effect = call
                with patch.object(generation, "build_agent_graph"), patch.object(
                    generation, "validate_dsl_dependencies", side_effect=validated.append
                ):
                    generation.DatamodelGenerationSteps._generate_dsl_modules(pipeline, manifest, root)
                (root / "family_hello.py").unlink()
                self.assertEqual(delegate._calls, ["format of Hello"])
                return prompts, evidence

            self.assertEqual(run(False), run(True))
