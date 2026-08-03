from dataclasses import dataclass
from typing import Any

import httpx


class ForgeAPIError(RuntimeError):
    """Raised when the Project Forge API rejects a request."""


class BackendUnavailable(ForgeAPIError):
    """Raised when the API cannot be reached."""


@dataclass(frozen=True)
class ArtifactDownload:
    data: bytes
    content_type: str
    filename: str


class ForgeAPIClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 10.0,
        api_key: str = "",
        client: httpx.Client | None = None,
    ) -> None:
        normalized_url = (
            base_url if "://" in base_url else f"http://{base_url}"
        )
        self.base_url = normalized_url.rstrip("/")
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=timeout)

    def health(self) -> dict[str, Any]:
        return self._mapping(self._json("GET", "/health"), "health")

    def list_workflows(self) -> list[dict[str, Any]]:
        payload = self._json("GET", "/api/v1/workflows")
        if not isinstance(payload, list):
            raise ForgeAPIError("Workflow list response is malformed")
        return [self._mapping(item, "workflow") for item in payload]

    def get_workflow(self, workflow_id: str) -> dict[str, Any]:
        return self._mapping(
            self._json("GET", f"/api/v1/workflows/{workflow_id}"),
            "workflow",
        )

    def create_workflow(
        self,
        *,
        goal: str,
        workflow_type: str,
        niche: str | None,
        product_direction: str | None,
        max_workflow_cost: float,
    ) -> dict[str, Any]:
        return self._mapping(
            self._json(
                "POST",
                "/api/v1/workflows",
                json={
                    "goal": goal,
                    "workflow_type": workflow_type,
                    "niche": niche or None,
                    "product_direction": product_direction or None,
                    "max_workflow_cost": max_workflow_cost,
                },
            ),
            "workflow",
        )

    def cancel_workflow(self, workflow_id: str) -> dict[str, Any]:
        return self._mapping(
            self._json("POST", f"/api/v1/workflows/{workflow_id}/cancel"),
            "workflow",
        )

    def retry_workflow(self, workflow_id: str) -> dict[str, Any]:
        return self._mapping(
            self._json("POST", f"/api/v1/workflows/{workflow_id}/retry"),
            "workflow",
        )

    def list_artifacts(self, workflow_id: str) -> list[dict[str, Any]]:
        payload = self._json(
            "GET",
            f"/api/v1/workflows/{workflow_id}/artifacts",
        )
        if not isinstance(payload, list):
            raise ForgeAPIError("Artifact list response is malformed")
        return [self._mapping(item, "artifact") for item in payload]

    def download_artifact(self, artifact_id: str) -> ArtifactDownload:
        response = self._request(
            "GET",
            f"/api/v1/artifacts/{artifact_id}/download",
        )
        disposition = response.headers.get("content-disposition", "")
        filename = _filename_from_disposition(disposition) or "artifact.bin"
        return ArtifactDownload(
            data=response.content,
            content_type=response.headers.get(
                "content-type",
                "application/octet-stream",
            ),
            filename=filename,
        )

    def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self._request(method, path, **kwargs)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ForgeAPIError("Backend returned invalid JSON") from exc
        if not isinstance(payload, dict | list):
            raise ForgeAPIError("Backend JSON response is malformed")
        return payload

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self.client.request(
                method,
                f"{self.base_url}{path}",
                headers=(
                    {"X-Forge-API-Key": self.api_key} if self.api_key else None
                ),
                **kwargs,
            )
        except httpx.RequestError as exc:
            raise BackendUnavailable(
                f"Project Forge API is unavailable at {self.base_url}"
            ) from exc
        if response.is_error:
            message = _error_message(response)
            raise ForgeAPIError(
                f"Backend request failed ({response.status_code}): {message}"
            )
        return response

    @staticmethod
    def _mapping(value: Any, label: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ForgeAPIError(f"Backend {label} response is malformed")
        return value


def _error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text or response.reason_phrase
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return str(error["message"])
        detail = payload.get("detail")
        if isinstance(detail, str):
            return detail
    return response.reason_phrase


def _filename_from_disposition(value: str) -> str | None:
    marker = "filename="
    for part in value.split(";"):
        candidate = part.strip()
        if candidate.lower().startswith(marker):
            return candidate[len(marker) :].strip('"')
    return None
