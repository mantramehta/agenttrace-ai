"""Agent version configuration: a TOML file naming the model and limits, plus a prompt file.

There is no default model and no default limit: every field of a version file is required, and
an unknown field is an error. The config hash covers the fields and the exact prompt bytes, so a
result can always be tied to the configuration that produced it.

TOML (standard-library `tomllib`) is used instead of YAML to avoid adding a dependency.
"""

import hashlib
import json
import re
import tomllib
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from agenttrace.llm.types import Effort
from shopdesk.agent import AgentConfig

VERSIONS_DIR = Path(__file__).resolve().parent
_PROMPT_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class VersionConfigError(ValueError):
    """The version file is missing, malformed, or incomplete. Messages never echo file content."""


class VersionFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,31}$")]
    model: str = Field(min_length=1, max_length=128)
    effort: Effort
    max_output_tokens: int = Field(ge=1)
    max_input_tokens: int = Field(ge=1)  # pre-request input ceiling enforced by the cost meter
    max_llm_turns: int = Field(ge=1, le=20)
    max_tool_calls: int = Field(ge=0, le=50)
    system_prompt_file: str


class LoadedVersion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    config: AgentConfig
    max_input_tokens: int
    config_sha256: str


def config_hash(fields: dict[str, Any], system_prompt: str) -> str:
    canonical = json.dumps(
        {"fields": fields, "system_prompt": system_prompt}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_version(path: Path) -> LoadedVersion:
    """Load and validate a version file and its prompt (a plain file name next to the TOML)."""
    source = Path(path)
    try:
        data = tomllib.loads(source.read_text(encoding="utf-8"))
        fields = VersionFile.model_validate(data)
    except (OSError, tomllib.TOMLDecodeError):
        raise VersionConfigError("version file could not be read") from None
    except ValidationError as exc:
        names = ", ".join(sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]}))
        raise VersionConfigError(f"version file is invalid: {names or 'schema'}") from None
    if not _PROMPT_FILE.fullmatch(fields.system_prompt_file):
        raise VersionConfigError("system_prompt_file must be a plain file name")
    try:
        prompt = (source.parent / fields.system_prompt_file).read_text(encoding="utf-8")
    except OSError:
        raise VersionConfigError("system prompt file could not be read") from None
    if not prompt.strip():
        raise VersionConfigError("system prompt file is empty")
    try:
        config = AgentConfig(
            model=fields.model,
            max_output_tokens=fields.max_output_tokens,
            max_llm_turns=fields.max_llm_turns,
            max_tool_calls=fields.max_tool_calls,
            system_prompt=prompt.strip(),
            effort=fields.effort,
        )
    except ValidationError:
        raise VersionConfigError("version values are invalid") from None
    return LoadedVersion(
        version=fields.version,
        config=config,
        max_input_tokens=fields.max_input_tokens,
        config_sha256=config_hash(fields.model_dump(mode="json"), prompt),
    )
