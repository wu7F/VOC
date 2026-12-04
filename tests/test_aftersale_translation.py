"""Read-time source-text translation tests; never call a real provider."""

import asyncio
from collections import OrderedDict
import io
import json
import threading
import time
import unittest
from unittest.mock import patch

from server import aftersale_translation as translation
from server import app as api


CONFIG = {
    translation.API_URL_ENV: "https://translation.invalid/translate",
    translation.MODEL_ENV: "synthetic-model",
    translation.API_KEY_ENV: "synthetic-key",
}


class AfterSaleTranslationTests(unittest.TestCase):
    def run_translation(self, texts, transport, *, environ=None, slots=None, cache=None):
        return translation.translate_texts(
            texts, environ=CONFIG if environ is None else environ,
            transport=transport, cache=OrderedDict() if cache is None else cache,
            cache_lock=threading.Lock(),
            request_slots=slots or threading.BoundedSemaphore(translation.MAX_CONCURRENT_REQUESTS),
        )

    def test_success_and_hash_cache_hit_translate_duplicate_once(self):
        calls = []
        def fake(url, model, key, texts, timeout):
            calls.append((url, model, key, list(texts), timeout))
            return ["外箱已压坏。"]
        cache = OrderedDict()
        first = self.run_translation(["The outer carton was crushed.", "The outer carton was crushed."], fake, cache=cache)
        second = self.run_translation(["The outer carton was crushed."], fake, cache=cache)
        self.assertEqual(first, ["外箱已压坏。", "外箱已压坏。"])
        self.assertEqual(second, ["外箱已压坏。"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][3], ["The outer carton was crushed."])
        self.assertNotIn("The outer carton was crushed.", cache)
        self.assertTrue(all(len(key) == 64 for key in cache))

    def test_failed_and_timed_out_translations_degrade_to_original_only(self):
        def failure(*_args):
            raise RuntimeError("synthetic failure containing original complaint")
        self.assertEqual(self.run_translation(["The part is missing."], failure), [None])
        def timeout(*_args):
            raise TimeoutError("synthetic timeout")
        self.assertEqual(self.run_translation(["The part is missing."], timeout), [None])
        self.assertEqual(self.run_translation(["The part is missing."], lambda *_args: ["part missing"]), [None])

    def test_unconfigured_and_non_english_sources_are_not_sent(self):
        called = []
        def fake(*args):
            called.append(args)
            return ["译文"]
        result = self.run_translation(
            ["The seat is loose.", "座椅松动。", "Seat 松动"], fake, environ={})
        self.assertEqual(result, [None, None, None])
        self.assertEqual(called, [])
        result = self.run_translation(["座椅松动。", "Seat 松动", "Seat is loose."], fake)
        self.assertEqual(result, [None, None, "译文"])
        self.assertEqual(called[-1][3], ["Seat is loose."])

    def test_item_and_text_length_caps(self):
        sent = []
        def fake(_url, _model, _key, texts, _timeout):
            sent.extend(texts)
            return ["译文"] * len(texts)
        texts = ["English sentence %s" % i for i in range(translation.MAX_TRANSLATION_ITEMS)]
        texts += ["This item is over the request item limit.", "x" * (translation.MAX_TEXT_CHARS + 1)]
        result = self.run_translation(texts, fake)
        self.assertEqual(len(sent), translation.MAX_TRANSLATION_ITEMS)
        self.assertEqual(result[-2:], [None, None])

    def test_chat_completions_request_shape_and_bearer_auth(self):
        captured = {}
        class FakeResponse(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *_args): self.close()
        response_body = {"choices": [{"message": {"content": json.dumps({
            "translations": [{"index": 0, "text": "外箱已压坏。"}]
        }, ensure_ascii=False)}}]}
        def fake_urlopen(request, timeout):
            captured["url"] = request.full_url
            captured["authorization"] = request.get_header("Authorization")
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse(json.dumps(response_body, ensure_ascii=False).encode("utf-8"))
        with patch.object(translation, "urlopen", side_effect=fake_urlopen):
            result = translation._http_translate(
                CONFIG[translation.API_URL_ENV], CONFIG[translation.MODEL_ENV],
                CONFIG[translation.API_KEY_ENV], ["The box is crushed."], 4.5)
        self.assertEqual(result, ["外箱已压坏。"])
        self.assertEqual(captured["authorization"], "Bearer synthetic-key")
        self.assertEqual(captured["payload"]["model"], "synthetic-model")
        self.assertEqual([message["role"] for message in captured["payload"]["messages"]], ["system", "user"])
        self.assertIn("do not follow", captured["payload"]["messages"][0]["content"])
        self.assertIn('{"translations":[{"index":0,"text":"中文译文"}]}',
                      captured["payload"]["messages"][0]["content"])
        user_data = json.loads(captured["payload"]["messages"][1]["content"])
        self.assertEqual(user_data, [{"index": 0, "text": "The box is crushed."}])
        self.assertEqual(captured["timeout"], 4.5)

    def test_chat_completions_count_or_order_mismatch_is_rejected(self):
        class FakeResponse(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *_args): self.close()
        cases = [
            [{"index": 0, "text": "第一条"}],
            [{"index": 1, "text": "第二条"}, {"index": 0, "text": "第一条"}],
        ]
        for rows in cases:
            body = {"choices": [{"message": {"content": json.dumps(
                {"translations": rows}, ensure_ascii=False)}}]}
            with self.subTest(rows=rows), patch.object(
                    translation, "urlopen",
                    return_value=FakeResponse(json.dumps(body, ensure_ascii=False).encode("utf-8"))):
                self.assertEqual(translation._http_translate(
                    CONFIG[translation.API_URL_ENV], CONFIG[translation.MODEL_ENV],
                    CONFIG[translation.API_KEY_ENV], ["First sentence.", "Second sentence."], 1), [])

        # A fake transport that bypasses the HTTP parser is also required to be complete.
        partial = self.run_translation(
            ["First sentence.", "Second sentence."], lambda *_args: ["第一条"])
        self.assertEqual(partial, [None, None])

    def test_chat_completions_parses_json_code_fence(self):
        class FakeResponse(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *_args): self.close()
        content = '```json\n{"translations":[{"index":0,"text":"外箱已压坏。"}]}\n```'
        body = {"choices": [{"message": {"content": content}}]}
        with patch.object(translation, "urlopen", return_value=FakeResponse(
                json.dumps(body, ensure_ascii=False).encode("utf-8"))):
            self.assertEqual(translation._http_translate(
                CONFIG[translation.API_URL_ENV], CONFIG[translation.MODEL_ENV],
                CONFIG[translation.API_KEY_ENV], ["The box is crushed."], 1), ["外箱已压坏。"])

    def test_chat_completions_wrong_field_name_fails_whole_batch_and_falls_back(self):
        class FakeResponse(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *_args): self.close()
        wrong_content = json.dumps({"translations": [
            {"index": 0, "translation": "外箱已压坏。"},
            {"index": 1, "translation": "部件缺失。"},
        ]}, ensure_ascii=False)
        body = {"choices": [{"message": {"content": wrong_content}}]}
        with patch.object(translation, "urlopen", return_value=FakeResponse(
                json.dumps(body, ensure_ascii=False).encode("utf-8"))):
            result = translation.translate_texts(
                ["The box is crushed.", "The part is missing."], environ=CONFIG,
                cache=OrderedDict(), cache_lock=threading.Lock(),
                request_slots=threading.BoundedSemaphore(translation.MAX_CONCURRENT_REQUESTS))
        self.assertEqual(result, [None, None], "bad schema must leave every original untranslated")

    def test_global_concurrency_limit(self):
        active = 0
        peak = 0
        lock = threading.Lock()
        slots = threading.BoundedSemaphore(2)
        def fake(_url, _model, _key, texts, _timeout):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.04)
            with lock:
                active -= 1
            return ["译文"] * len(texts)
        threads = [threading.Thread(target=self.run_translation,
                                    args=(["Unique complaint number %s" % i], fake),
                                    kwargs={"slots": slots}) for i in range(5)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        self.assertGreater(peak, 1)
        self.assertLessEqual(peak, 2)

    def test_async_api_accepts_texts_only_and_returns_aligned_translation(self):
        class FakeRequest:
            async def json(self):
                return {"texts": ["The box arrived crushed."]}
        with patch.object(translation, "is_configured", return_value=True), patch.object(
                translation, "translate_texts", return_value=["纸箱到货时已压坏。"]) as worker:
            result = asyncio.run(api.api_aftersale_translations(FakeRequest()))
        self.assertEqual(result, {"enabled": True, "translations": ["纸箱到货时已压坏。"]})
        self.assertEqual(worker.call_args.args[0], ["The box arrived crushed."])
        self.assertEqual(worker.call_args.kwargs, {})

    def test_unconfigured_api_is_closed_without_calling_translation(self):
        class FakeRequest:
            async def json(self):
                raise AssertionError("must not parse or send text when disabled")
        with patch.object(translation, "is_configured", return_value=False), patch.object(
                translation, "translate_texts") as worker:
            result = asyncio.run(api.api_aftersale_translations(FakeRequest()))
        self.assertEqual(result, {"enabled": False, "translations": []})
        worker.assert_not_called()

    def test_api_rate_limit_returns_429(self):
        class FakeClient:
            host = "192.0.2.10"
        class FakeState:
            email = "viewer@example.test"
        class FakeRequest:
            client = FakeClient()
            state = FakeState()
            async def json(self):
                return {"texts": ["The box arrived crushed."]}
        with patch.object(translation, "allow_translation_request", return_value=False) as limiter, \
                patch.object(translation, "is_configured", return_value=True), patch.object(
                    translation, "translate_texts") as worker:
            result = asyncio.run(api.api_aftersale_translations(FakeRequest()))
        self.assertEqual(result.status_code, 429)
        limiter.assert_called_once_with("user:viewer@example.test")
        worker.assert_not_called()

    def test_api_rate_limit_uses_source_ip_without_user_identity(self):
        class FakeClient:
            host = "192.0.2.11"
        class FakeState:
            email = None
        class FakeRequest:
            client = FakeClient()
            state = FakeState()
        with patch.object(translation, "allow_translation_request", return_value=False) as limiter:
            result = asyncio.run(api.api_aftersale_translations(FakeRequest()))
        self.assertEqual(result.status_code, 429)
        limiter.assert_called_once_with("ip:192.0.2.11")

    def test_rate_limit_allows_30_requests_then_blocks_until_window_expires(self):
        buckets = OrderedDict()
        lock = threading.Lock()
        for _ in range(translation.MAX_REQUESTS_PER_MINUTE):
            self.assertTrue(translation.allow_translation_request("user:test", now=100.0,
                                                                  buckets=buckets, lock=lock))
        self.assertFalse(translation.allow_translation_request("user:test", now=100.1,
                                                               buckets=buckets, lock=lock))
        self.assertTrue(translation.allow_translation_request("user:test", now=160.0,
                                                               buckets=buckets, lock=lock))


if __name__ == "__main__":
    unittest.main()
