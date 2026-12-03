from hashlib import sha256
from pathlib import Path

from app.modules.closing_agent.domain.plan import PROMPT_VERSION

PROMPTS = Path(__file__).parents[1] / "prompts"


def load_prompt(version: str = PROMPT_VERSION) -> tuple[str, str]:
    """The system prompt for a version, and its hash for the run's record."""
    text = (PROMPTS / f"{version}.md").read_text("utf-8")
    return text, sha256(text.encode("utf-8")).hexdigest()
