import json

import httpx

from app.llm.base import LLMClient, StructuredModel


class OpenAILLMClient(LLMClient):
    """Small OpenAI adapter isolated behind the provider-neutral interface."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = 60.0,
        reasoning_effort: str | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._reasoning_effort = reasoning_effort

    async def generate_structured(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response_model: type[StructuredModel],
    ) -> StructuredModel:
        if not self._api_key:
            raise RuntimeError("OPENAI_API_KEY is required for a live LLM call")
        schema = response_model.model_json_schema()
        payload = {
            "model": model,
            "input": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": response_model.__name__,
                    "schema": schema,
                    "strict": True,
                }
            },
        }
        if self._reasoning_effort:
            payload["reasoning"] = {"effort": self._reasoning_effort}
        headers = {"Authorization": f"Bearer {self._api_key}"}
        async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
            response = await client.post(
                f"{self._base_url}/responses", headers=headers, json=payload
            )
            response.raise_for_status()
        body = response.json()
        return response_model.model_validate(
            json.loads(self._extract_output_text(body))
        )

    @staticmethod
    def _extract_output_text(body: dict[str, object]) -> str:
        output = body.get("output")
        if not isinstance(output, list):
            raise ValueError("OpenAI response did not contain output items")
        for item in output:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "output_text":
                    continue
                output_text = part.get("text")
                if isinstance(output_text, str):
                    return output_text
        raise ValueError("OpenAI response did not contain output text")
