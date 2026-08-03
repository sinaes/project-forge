from pathlib import Path


class PromptLoader:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or Path(__file__).resolve().parents[2] / "prompts"

    def load(self, agent_name: str, version: str) -> str:
        path = self.root / agent_name / f"{version}.md"
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(f"Unable to load prompt: {path}") from exc
