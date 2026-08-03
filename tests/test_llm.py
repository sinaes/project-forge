import pytest

from app.llm.openai import OpenAILLMClient


def test_extracts_text_from_raw_responses_api_shape() -> None:
    body: dict[str, object] = {
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": '{"status":"completed"}',
                    }
                ],
            }
        ]
    }

    assert OpenAILLMClient._extract_output_text(body) == '{"status":"completed"}'


def test_missing_output_text_is_rejected() -> None:
    with pytest.raises(ValueError, match="output text"):
        OpenAILLMClient._extract_output_text({"output": []})
