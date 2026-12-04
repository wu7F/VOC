# -*- coding: utf-8 -*-
"""Optional, read-only translation for grouped aftersale source text.

The configured endpoint uses a small provider-neutral JSON contract:
POST {"model": ..., "target_language": "zh-CN", "texts": [source, ...]}
and returns {"translations": [translated, ...]}. Only source strings are sent;
the endpoint URL, model and credential are supplied by the operator.
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import os
import re
import threading
from urllib.request import Request, urlopen

API_URL_ENV = "VOC_TRANSLATION_API_URL"
MODEL_ENV = "VOC_TRANSLATION_MODEL"
API_KEY_ENV = "VOC_TRANSLATION_API_KEY"

MAX_TRANSLATION_ITEMS = 16
MAX_TEXT_CHARS = 2500
MAX_TRANSLATION_CHARS = 5000
MAX_CACHE_ITEMS = 2000
DEFAULT_TIMEOUT_SECONDS = 8.0
MAX_CONCURRENT_REQUESTS = 2

_CACHE: OrderedDict[str, str] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_REQUEST_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
_LATIN_RE = re.compile(r"[A-Za-z]")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")


def is_english_source(text: str) -> bool:
    """Conservative language gate: Latin text only; mixed/CJK text stays as-is."""
    return isinstance(text, str) and bool(_LATIN_RE.search(text)) and not _CJK_RE.search(text)


def is_chinese_translation(text: str) -> bool:
    return isinstance(text, str) and bool(_CJK_RE.search(text)) and len(text) <= MAX_TRANSLATION_CHARS


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _configuration(environ=None):
    env = os.environ if environ is None else environ
    url = str(env.get(API_URL_ENV, "")).strip()
    model = str(env.get(MODEL_ENV, "")).strip()
    key = str(env.get(API_KEY_ENV, "")).strip()
    return (url, model, key) if url and model and key else None


def is_configured(environ=None) -> bool:
    return _configuration(environ) is not None


def _http_translate(url, model, api_key, texts, timeout):
    payload = json.dumps({
        "model": model,
        "target_language": "zh-CN",
        "texts": texts,
    }, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=payload, method="POST", headers={
        "Authorization": "Bearer " + api_key,
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
    })
    with urlopen(request, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8"))
    values = result.get("translations") if isinstance(result, dict) else None
    if not isinstance(values, list):
        return []
    return values


def translate_texts(texts, *, environ=None, transport=None, timeout=DEFAULT_TIMEOUT_SECONDS,
                    cache=None, cache_lock=None, request_slots=None):
    """Translate a bounded list, returning aligned strings or None on any failure.

    `transport` is injectable so tests never contact an external service. Cache keys
    contain only SHA-256 digests; source text is not persisted or logged.
    """
    source = list(texts) if isinstance(texts, (list, tuple)) else []
    output = [None] * len(source)
    config = _configuration(environ)
    if config is None:
        return output

    store = _CACHE if cache is None else cache
    lock = _CACHE_LOCK if cache_lock is None else cache_lock
    slots = _REQUEST_SLOTS if request_slots is None else request_slots
    url, model, api_key = config
    pending: OrderedDict[str, str] = OrderedDict()
    hashes = [None] * len(source)

    for index, value in enumerate(source[:MAX_TRANSLATION_ITEMS]):
        if not isinstance(value, str) or len(value) > MAX_TEXT_CHARS or not is_english_source(value):
            continue
        digest = _digest(value)
        hashes[index] = digest
        with lock:
            translated = store.get(digest)
            if translated:
                store.move_to_end(digest)
                output[index] = translated
                continue
        pending.setdefault(digest, value)

    if not pending:
        return output
    if not slots.acquire(timeout=max(0.0, float(timeout))):
        return output
    try:
        # A concurrent request may have populated some entries while this one waited.
        with lock:
            uncached = [(digest, text) for digest, text in pending.items() if digest not in store]
            for digest, text in pending.items():
                translated = store.get(digest)
                if translated:
                    store.move_to_end(digest)
                    for index, value in enumerate(hashes):
                        if value == digest:
                            output[index] = translated
        if uncached:
            send = transport or _http_translate
            try:
                results = send(url, model, api_key, [text for _digest_value, text in uncached], timeout)
            except Exception:
                # Do not log exceptions: HTTP client messages may include request details.
                results = []
            if not isinstance(results, (list, tuple)):
                results = []
            with lock:
                for (digest, _text), translated in zip(uncached, results):
                    if is_chinese_translation(translated) and translated.strip():
                        store[digest] = translated.strip()
                        store.move_to_end(digest)
                while len(store) > MAX_CACHE_ITEMS:
                    store.popitem(last=False)

        with lock:
            for index, digest in enumerate(hashes):
                if digest:
                    output[index] = store.get(digest)
    finally:
        slots.release()
    return output
