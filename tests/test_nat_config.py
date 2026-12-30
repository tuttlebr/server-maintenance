import copy
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from nat.prepare_config import prepare_config
from nat import ingest


class NatConfigTests(unittest.TestCase):
    def setUp(self):
        self.config = yaml.safe_load((Path(__file__).parents[1] / "nat" / "config.yml").read_text())

    def test_unconfigured_optional_mcp_integrations_are_removed(self):
        for env in ({}, {"KUBERNETES_MCP_TOKEN": "test-token"}, {"KUBERNETES_MCP_SERVER": "http://example.test/mcp"}):
            with self.subTest(configured_fields=list(env)):
                config = prepare_config(copy.deepcopy(self.config), env)
                self.assertEqual(config["function_groups"], {})
                self.assertEqual(config["authentication"], {})
                self.assertEqual(config["workflow"]["tool_names"], ["fleet_docs", "fleet_job_logs"])

    def test_configured_kubernetes_group_is_exposed_with_its_auth_provider(self):
        env = {"KUBERNETES_MCP_SERVER": "http://example.test/mcp", "KUBERNETES_MCP_TOKEN": "test-token"}
        config = prepare_config(copy.deepcopy(self.config), env)
        self.assertEqual(set(config["function_groups"]), {"k8s_mcp_server"})
        server = config["function_groups"]["k8s_mcp_server"]["server"]
        self.assertIn(server["auth_provider"], config["authentication"])
        self.assertEqual(config["workflow"]["tool_names"], ["fleet_docs", "fleet_job_logs", "k8s_mcp_server"])

    def test_agent_supports_history_system_prompt_and_streaming(self):
        self.assertEqual(self.config["workflow"]["_type"], "tool_calling_agent")
        self.assertEqual(self.config["llms"]["fleet_llm"]["api_type"], "chat_completion")

    def test_async_job_pool_shares_the_chat_process(self):
        config = prepare_config(copy.deepcopy(self.config), {})
        front_end = config["general"]["front_end"]
        self.assertEqual(front_end["_type"], "fastapi")
        self.assertEqual(front_end["dask_workers"], "threads")
        self.assertEqual(front_end["max_running_async_jobs"], 1)
        self.assertEqual(front_end["dask_threads_per_worker"], 1)

    def test_reranking_disabled_without_explicit_endpoint(self):
        config = prepare_config(copy.deepcopy(self.config), {"RERANK_MODEL": "test", "RERANK_API_KEY": "key"})
        for name in ("fleet_docs", "fleet_job_logs"):
            self.assertEqual(config["functions"][name]["_type"], "nat_retriever")

    def test_reranking_wraps_both_searches_and_preserves_final_counts(self):
        config = prepare_config(copy.deepcopy(self.config), {"RERANK_BASE_URL": " http://reranker:8000/v1/ "})
        for name, count in (("fleet_docs", 3), ("fleet_job_logs", 20)):
            function = config["functions"][name]
            self.assertEqual(function["_type"], "fleet_reranked_retriever")
            self.assertEqual(function["base_url"], "http://reranker:8000/v1")
            self.assertEqual(function["top_k"], count)
            self.assertEqual(function["candidate_k"], 40)
            self.assertEqual(function["api_key"], "")
            self.assertEqual(function["api_format"], "rerank")
        vector_only = prepare_config(copy.deepcopy(self.config), {})
        self.assertEqual(config["workflow"]["tool_names"], vector_only["workflow"]["tool_names"])

    def test_reranker_settings_override_defaults(self):
        config = prepare_config(copy.deepcopy(self.config), {
            "RERANK_BASE_URL": "http://reranker/v1", "RERANK_API_KEY": "dedicated-key",
            "RERANK_MODEL": "served-model", "RERANK_API_FORMAT": "nim",
            "RERANK_CANDIDATE_K": "80", "RERANK_TIMEOUT_SECONDS": "5",
        })
        function = config["functions"]["fleet_docs"]
        self.assertEqual(function["candidate_k"], 80)
        self.assertEqual(function["model_name"], "served-model")
        self.assertEqual(function["api_key"], "dedicated-key")
        self.assertEqual(function["api_format"], "nim")
        self.assertEqual(function["timeout"], 5)

    def test_prepared_config_preserves_the_canonical_system_prompt(self):
        config = prepare_config(copy.deepcopy(self.config), {})
        runtime_config = yaml.safe_load(yaml.safe_dump(config, sort_keys=False))
        self.assertEqual(runtime_config["workflow"]["system_prompt"], self.config["workflow"]["system_prompt"])

    def test_embedding_outage_leaves_empty_docs_collection_ready(self):
        collection = MagicMock(num_entities=0)
        def fail_embeddings(texts):
            collection.load.assert_called_once()
            raise RuntimeError("embedding service unavailable")
        with (
            patch.object(ingest, "wait_for_milvus"),
            patch.object(ingest, "EMBED_DIM", 2048),
            patch.object(ingest, "API_KEY", "test-key"),
            patch.object(ingest, "ensure_job_log_collection"),
            patch.object(ingest.utility, "has_collection", return_value=False),
            patch.object(ingest, "create_collection", return_value=collection),
            patch.object(ingest.os.path, "exists", return_value=True),
            patch.object(ingest, "load_and_split_docs", return_value=[{"text": "test guidance"}]),
            patch.object(ingest, "embed_texts", side_effect=fail_embeddings),
        ):
            with self.assertRaisesRegex(RuntimeError, "embedding service unavailable"):
                ingest.main()
        collection.insert.assert_not_called()


if __name__ == "__main__":
    unittest.main()
