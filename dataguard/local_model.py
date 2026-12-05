"""Use the workspace's loopback Ollama endpoint for bounded JSON replies."""

import json
from contextlib import closing
from http.client import HTTPConnection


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
