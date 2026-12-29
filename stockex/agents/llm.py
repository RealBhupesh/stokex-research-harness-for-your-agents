"""Claude client for the research committee.

The ``anthropic`` package is optional (``pip install 'stockex-harness[agents]'``)
and imported only when a committee runs. The SDK finds credentials itself, so
no key passes through this code.
"""

from dataclasses import dataclass
import json

DEFAULT_MODEL = "claude-opus-5-6"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(Exception):
    """One reviewer's call failed. ``fatal`` means every later call would fail too."""

    def __init__(self, code: str, message: str, *, fatal: bool = False):
        super().__init__(message)
        self.code, self.message, self.fatal = code, message, fatal


@dataclass(frozen=True)
class Reply:
    data: dict
    model: str
    input_tokens: int
    output_tokens: int


class ClaudeReviewer:
    def __init__(self, *, model: str = DEFAULT_MODEL, effort: str = "high", max_tokens: int = 32_000, client=None):
        if effort not in EFFORTS:
            raise ValueError(f"effort must be one of: {', '.join(EFFORTS)}")
        if not 1_024 <= max_tokens <= 128_000:
            raise ValueError("max_tokens must be from 1024 to 128000")
        try:
            import anthropic
        except ImportError as error:
            raise LLMError("ANTHROPIC_MISSING", "The committee needs the anthropic package: "
                           "pip install 'stockex-harness[agents]'", fatal=True) from error
        self._sdk, self.model, self.effort, self.max_tokens = anthropic, model, effort, max_tokens
        try:
            self._client = client or anthropic.Anthropic()
        except anthropic.AnthropicError as error:
            raise LLMError("ANTHROPIC_CREDENTIALS", "No Anthropic credentials were found: run `ant auth login` "
                           "or set ANTHROPIC_API_KEY", fatal=True) from error

    def review(self, system: str, evidence: str, task: str, schema: dict) -> Reply:
        """Ask for one JSON object. Anything but a complete, valid answer raises ``LLMError``."""
        sdk = self._sdk
        try:
            with self._client.beta.messages.stream(
                model=self.model,
                max_tokens=self.max_tokens,
                system=system,
                messages=[{"role": "user", "content": [
                    # Shared by every reviewer, so later calls read it from the cache.
                    {"type": "text", "text": evidence, "cache_control": {"type": "ephemeral"}},
                    {"type": "text", "text": task},
                ]}],
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
                betas=[_FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                message = stream.get_final_message()
        except (sdk.AuthenticationError, sdk.PermissionDeniedError) as error:
            raise LLMError("ANTHROPIC_CREDENTIALS", f"Anthropic refused the credentials (HTTP {error.status_code})",
                           fatal=True) from error
        except sdk.APIStatusError as error:
            raise LLMError("ANTHROPIC_HTTP_ERROR", f"Anthropic returned HTTP {error.status_code}",
                           fatal=error.status_code in (400, 404)) from error
        except sdk.APIConnectionError as error:
            raise LLMError("ANTHROPIC_UNREACHABLE", "Could not reach the Anthropic API") from error
        except sdk.AnthropicError as error:
            raise LLMError("ANTHROPIC_ERROR", f"The Anthropic client failed ({type(error).__name__})") from error
        except TypeError as error:
            # The SDK raises this when it cannot find any credential at request time.
            if "authentication" not in str(error).lower():
                raise
            raise LLMError("ANTHROPIC_CREDENTIALS", "No Anthropic credentials were found: run `ant auth login` "
                           "or set ANTHROPIC_API_KEY", fatal=True) from error
        except ValueError as error:
            raise LLMError("LLM_OUTPUT_INVALID", "The reviewer's answer was not valid JSON") from error
        if message.stop_reason != "end_turn":
            raise LLMError("LLM_INCOMPLETE", f"The reviewer stopped early ({message.stop_reason})")
        texts = [block.text for block in message.content if block.type == "text"]
        try:
            data = json.loads(texts[-1])
        except (IndexError, ValueError) as error:
            raise LLMError("LLM_OUTPUT_INVALID", "The reviewer's answer was not valid JSON") from error
        if not isinstance(data, dict):
            raise LLMError("LLM_OUTPUT_INVALID", "The reviewer's answer was not a JSON object")
        usage = message.usage
        read = (usage.cache_read_input_tokens or 0) + (usage.cache_creation_input_tokens or 0)
        return Reply(data, message.model, usage.input_tokens + read, usage.output_tokens)
