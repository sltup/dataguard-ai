"""Use the workspace's loopback Ollama endpoint for bounded JSON replies."""

import json
import math
from contextlib import closing
from http.client import HTTPConnection


def local_embeddings(model, texts):
    """An optional loopback-only encoder, with a bounded response and no text truncation."""
    data = json.dumps({"model": model, "input": texts, "truncate": False})
    with closing(HTTPConnection("127.0.0.1", 11434, timeout=5)) as connection:
        connection.request("POST", "/api/embed", data, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Encoder unavailable.")
        vectors = json.loads(response.read(4 * 1024 * 1024))["embeddings"]
    if not isinstance(vectors, list) or not vectors or len(vectors) != len(texts):
        raise ValueError("Incomplete embedding batch.")
    for vector in vectors:
        if (not isinstance(vector, list) or not 1 <= len(vector) <= 8192 or len(vector) != len(vectors[0])
                or not all(type(x) in (float, int) and math.isfinite(x) and abs(x) <= 1.001 for x in vector)
                or not any(vector)):
            raise ValueError("Invalid embedding.")
    return vectors


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON keys in model reply.")
    return result


def local_json(model, system, data, schema, *, timeout=10, output_tokens=140):
    payload = {
        "model": model, "stream": False, "options": {"temperature": 0, "num_predict": output_tokens},
        "format": schema, "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False, allow_nan=False)},
        ],
    }
    with closing(HTTPConnection("127.0.0.1", 11434, timeout=timeout)) as connection:
        connection.request("POST", "/api/chat", json.dumps(payload), {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            return None
        content = json.loads(response.read(65536))["message"]["content"]
        return json.loads(content, object_pairs_hook=unique_keys)
