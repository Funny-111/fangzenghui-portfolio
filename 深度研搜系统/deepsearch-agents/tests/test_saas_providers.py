import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import httpx
from app.saas.config import Settings
from app.saas.providers import ProviderFailure, Providers, UnknownConsumption, credits
from app.saas.security import public_query, safe_url


class ProviderTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"SAAS_MODEL_BASE_URL": "https://model.invalid/v1", "SAAS_MODEL": "test-model", "SAAS_MODEL_API_KEY": "test-only-not-real", "SAAS_TAVILY_API_KEY": "test-only-not-real"})
        self.env.start()
        self.provider = Providers(Settings(mode="live"))

    def tearDown(self):
        self.env.stop()

    def model_reply(self, content):
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200}})

    def test_malformed_model_output_keeps_platform_usage(self):
        with patch("app.saas.providers.httpx.Client") as client:
            client.return_value.__enter__.return_value.post.return_value = self.model_reply("not JSON")
            with self.assertRaises(ProviderFailure) as failure:
                self.provider.model("instruction", {"query": "test"}, 500)
            self.assertEqual(failure.exception.metrics["total_tokens"], 1200)

    def test_missing_usage_is_uncertain_not_free_retry(self):
        with patch("app.saas.providers.httpx.Client") as client:
            client.return_value.__enter__.return_value.post.return_value = httpx.Response(200, json={"choices": []})
            with self.assertRaises(UnknownConsumption):
                self.provider.model("instruction", {}, 500)

    def test_fake_citation_fails(self):
        with patch.object(self.provider, "model", return_value=({"title": "draft", "claims": [{"text": "Unsupported claim", "refs": ["invented-id"]}], "gaps": []}, {"total_tokens": 100})):
            with self.assertRaises(ProviderFailure):
                self.provider.report(SimpleNamespace(query="research"), {}, [{"id": "real-id", "excerpt": "source"}])

    def test_search_gets_only_public_brief_and_sanitizes_links(self):
        with patch("app.saas.providers.httpx.Client") as client:
            post = client.return_value.__enter__.return_value.post
            post.return_value = httpx.Response(200, json={"results": [{"title": "bad", "url": "javascript:alert(1)", "content": "bad"}, {"title": "public", "url": "https://public.example/page", "content": "public snippet"}]})
            evidence, metrics = self.provider.web("public product comparison")
            outgoing = post.call_args.kwargs["json"]
            self.assertEqual(outgoing["query"], "public product comparison")
            self.assertNotIn("messages", outgoing)
            self.assertEqual(len(evidence), 1)
            self.assertEqual(credits(metrics), 5)

    def test_token_and_credit_boundaries(self):
        self.assertEqual(credits({"total_tokens": 1001, "search_calls": 1}), 7)
        with self.assertRaises(ProviderFailure):
            self.provider.model("instruction", {"query": "x" * 9000}, 500)
        self.assertFalse(safe_url("file:///etc/passwd"))
        self.assertFalse(safe_url("https://user:password@example.com"))


if __name__ == "__main__":
    unittest.main()
