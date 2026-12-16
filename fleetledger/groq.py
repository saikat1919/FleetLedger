import json
from http.client import HTTPException, HTTPSConnection

from django.conf import settings


def structured_reply(name, instructions, facts, schema, timeout):
    payload = {
        "model": settings.GROQ_MODEL,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps(facts)},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": name, "strict": True, "schema": schema},
        },
        "reasoning_effort": "low",
    }
    return json_reply(payload, timeout)


def json_reply(payload, timeout):
    headers = {"Authorization": f"Bearer {settings.GROQ_API_KEY}", "Content-Type": "application/json"}
    connection = HTTPSConnection("api.groq.com", timeout=timeout)
    try:
        connection.request("POST", "/openai/v1/chat/completions", json.dumps(payload), headers)
        response = connection.getresponse()
        if response.status != 200:
            raise HTTPException("Groq generation unavailable")
        result = json.loads(response.read(65536))
    finally:
        connection.close()
    return json.loads(result["choices"][0]["message"]["content"])
