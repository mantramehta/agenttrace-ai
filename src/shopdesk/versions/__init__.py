"""Agent version configuration: a TOML file naming the model and limits, plus a prompt file.

There is no default model and no default limit: every field of a version file is required, and
an unknown field is an error. The config hash covers the fields and the exact prompt bytes, so a
result can always be tied to the configuration that produced it.

TOML (standard-library `tomllib`) is used instead of YAML to avoid adding a dependency.

RAG versions (M2.7, v3) add two tables that must appear together: `[rag]` (embedding provider,
model and dimensions, retrieval settings, the pinned corpus fingerprint) and `[judge]` (the
groundedness judge's model, effort and limits). Every value is explicit; TOML has no null, so
"no similarity threshold" is written `min_score = "none"`. Backward compatibility: the hash is
taken over the fields WITHOUT the absent optional tables, so v1/v2 hash exactly as before. For a
RAG version the judge's instruction-template hash is hashed too, so changing the judge prompt
changes the configuration identity.
"""

import hashlib
import json
import re
import tomllib
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from agenttrace.evaluation.judge import TEMPLATE_SHA256, JudgeConfig
from agenttrace.llm.types import Effort
from shopdesk.agent import AgentConfig
from shopdesk.knowledge.search import MAX_TOP_K, PolicySearchSettings

VERSIONS_DIR = Path(__file__).resolve().parent
_PROMPT_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class VersionConfigError(ValueError):
    """The version file is missing, malformed, or incomplete. Messages never echo file content."""


Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class RagSection(BaseModel):
    """Retrieval settings of a RAG version. No defaults: every value is written in the file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    embedding_provider: Literal["voyage"]  # the only real adapter
    embedding_model: str = Field(min_length=1, max_length=128)
    embedding_dimensions: StrictInt = Field(ge=1, le=4096)
    top_k: StrictInt = Field(ge=1, le=MAX_TOP_K)
    min_score: StrictFloat | Literal["none"]  # a cosine in [-1, 1], or explicitly no threshold
    max_evidence_chars: StrictInt = Field(ge=1)
    corpus_sha256: Sha256  # the exact knowledge corpus this version was built for

    @field_validator("min_score", mode="before")
    @classmethod
    def _one_spelling(cls, value: object) -> object:
        # 1 and 1.0 would hash differently for the same setting: only the float form is accepted.
        if isinstance(value, int):
            raise ValueError('min_score must be a float such as 0.3, or "none"')
        return value

    def search_settings(self) -> PolicySearchSettings:
        return PolicySearchSettings(
            top_k=self.top_k,
            min_score=None if self.min_score == "none" else self.min_score,
            max_evidence_chars=self.max_evidence_chars,
        )


class JudgeSection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(min_length=1, max_length=128)
    effort: Effort
    max_output_tokens: StrictInt = Field(ge=1)
    max_input_tokens: StrictInt = Field(ge=1)  # pre-request ceiling for the judge's cost meter
    max_claims: StrictInt = Field(ge=1)

    def judge_config(self) -> JudgeConfig:
        return JudgeConfig(
            model=self.model,
            max_output_tokens=self.max_output_tokens,
            max_claims=self.max_claims,
            effort=self.effort,
        )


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
    rag: RagSection | None = None  # M2.7: present only in RAG versions, together with `judge`
    judge: JudgeSection | None = None

    @model_validator(mode="after")
    def _rag_and_judge_together(self) -> Self:
        if (self.rag is None) != (self.judge is None):
            raise ValueError("rag and judge must both be present or both be absent")
        return self


class LoadedVersion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    config: AgentConfig
    max_input_tokens: int
    config_sha256: str
    rag: RagSection | None = None
    judge: JudgeSection | None = None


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
        if fields.rag is not None:
            fields.rag.search_settings()  # values the runtime would reject fail at load time
        if fields.judge is not None:
            fields.judge.judge_config()
    except ValidationError:
        raise VersionConfigError("version values are invalid: rag or judge") from None
    hashed = fields.model_dump(mode="json", exclude_none=True)  # v1/v2: exactly as before
    if fields.judge is not None:
        hashed["judge"]["template_sha256"] = TEMPLATE_SHA256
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
        config_sha256=config_hash(hashed, prompt),
        rag=fields.rag,
        judge=fields.judge,
    )
