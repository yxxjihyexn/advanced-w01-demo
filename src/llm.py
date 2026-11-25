"""모델 호출 방식 선택: Claude Code 헤드리스(claude -p) 또는 Anthropic API.

기본은 헤드리스(config.BACKEND == "cli")다. API 키를 쓰지 않고, 이 컴퓨터의 Claude Code 로그인으로 호출한다.
다른 파일은 `client.messages.create(...)` 한 가지 모양만 쓰기 때문에, 헤드리스 호출을 같은 모양으로 감싼 CliClient를 만들어 끼운다.

헤드리스 호출이 지키는 것
- 모델은 --model으로 고정(claude-haiku-5-5). 응답에 다른 모델이 섞여 쓰였으면 오류로 멈춘다 (모델은 haiku만 쓴다는 규칙).
- 지시문은 --system-prompt로 통째로 바꿔서 Claude Code의 기본 지시문과 CLAUDE.md가 섞이지 않게 한다.
- 도구·MCP·설정 파일·슬래시 명령·세션 저장을 모두 끈다. 빈 임시 폴더에서 실행한다.
- 출력 형식은 --json-schema로 강제하고, 돌아온 structured_output을 JSON 글자로 바꿔 기존 코드에 넘긴다.
- ANTHROPIC_API_KEY 등은 실행하는 프로세스에서 지워서, 키가 있어도 키가 아니라 로그인으로 호출되게 한다.
"""
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import anthropic

from src import config

CALL_TIMEOUT_SEC = 180
STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")


class CliError(Exception):
    """헤드리스 호출이 다시 해도 소용없는 오류로 끝났다 (설정 오류, 모델 혼입 등)."""


class CliRetryableError(CliError):
    """잠시 뒤 다시 하면 될 수 있는 오류 (시간 초과, 429·서버 오류, 실행 실패)."""


# 호출 쪽이 한 번에 잡을 수 있게 묶어 둔다.
API_ERRORS = (anthropic.APIError, CliError)
RETRYABLE_ERRORS = (anthropic.RateLimitError, anthropic.InternalServerError, anthropic.APIConnectionError,
                    anthropic.APITimeoutError, CliRetryableError)


@dataclass
class _Block:
    type: str
    text: str = ""


@dataclass
class _Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass
class _Response:
    content: list
    usage: _Usage
    stop_reason: str = "end_turn"
    model: str = ""
    cost_usd: float | None = None
    raw: dict = field(default_factory=dict)


def find_claude_exe() -> str:
    """claude 실행 파일 위치. .cmd 껍데기는 여러 줄짜리 인자를 잘라 먹어서, 안쪽의 실제 .exe를 직접 부른다."""
    env = os.environ.get("CLAUDE_CODE_EXE")
    if env and Path(env).exists():
        return env
    found = shutil.which("claude")
    if found:
        base = Path(found).resolve().parent
        exe = base / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if exe.exists():
            return str(exe)
        if Path(found).suffix.lower() == ".exe":
            return found
    appdata = os.environ.get("APPDATA")
    if appdata:
        exe = Path(appdata) / "npm" / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if exe.exists():
            return str(exe)
    raise CliError("claude 실행 파일을 찾지 못했어요. Claude Code가 설치돼 있는지, 또는 환경변수 CLAUDE_CODE_EXE를 확인하세요.")


def _system_text(system) -> str:
    if isinstance(system, str):
        return system
    return "\n\n".join(b["text"] for b in (system or []) if b.get("type") == "text")


def _user_text(messages: list) -> str:
    if len(messages) != 1 or messages[0]["role"] != "user" or not isinstance(messages[0]["content"], str):
        raise CliError("헤드리스 호출기는 사용자 메시지 1개(글자)만 지원해요.")
    return messages[0]["content"]


class _Messages:
    def __init__(self, owner: "CliClient"):
        self._owner = owner

    def create(self, *, model: str, system=None, messages: list, output_config: dict | None = None, **ignored) -> _Response:
        # max_tokens, thinking 등 SDK 전용 인자는 받아서 무시한다 (헤드리스는 같은 기본값으로 생각한다).
        return self._owner._call(model, _system_text(system), _user_text(messages), output_config)


class CliClient:
    """anthropic.Anthropic()처럼 .messages.create(...)를 가진 객체. 안에서는 claude -p를 부른다."""

    def __init__(self, timeout: int = CALL_TIMEOUT_SEC, effort: str | None = None):
        self.exe = find_claude_exe()
        self.timeout = timeout
        self.effort = effort
        self.workdir = tempfile.mkdtemp(prefix="cc_headless_")  # 빈 폴더: 프로젝트의 CLAUDE.md 등이 따라오지 않게
        self.messages = _Messages(self)

    def _env(self) -> dict:
        return {k: v for k, v in os.environ.items() if k not in STRIP_ENV}

    def _call(self, model: str, system_text: str, user_text: str, output_config: dict | None) -> _Response:
        cmd = [self.exe, "-p", "--model", model, "--system-prompt", system_text, "--tools", "",
               "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
               "--no-session-persistence", "--output-format", "json"]
        schema = ((output_config or {}).get("format") or {}).get("schema")
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema, ensure_ascii=False)]
        if self.effort:
            cmd += ["--effort", self.effort]
        try:
            proc = subprocess.run(cmd, input=user_text, capture_output=True, text=True, encoding="utf-8",
                                  cwd=self.workdir, env=self._env(), timeout=self.timeout)
        except subprocess.TimeoutExpired as e:
            raise CliRetryableError(f"헤드리스 호출이 {self.timeout}초 안에 끝나지 않았어요") from e
        except OSError as e:
            raise CliRetryableError(f"헤드리스 실행 실패: {e}") from e

        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise CliRetryableError(f"헤드리스 응답이 JSON이 아니에요 (종료 코드 {proc.returncode}): {(proc.stdout or proc.stderr)[:200]}") from e

        if data.get("is_error") or proc.returncode != 0:
            status = data.get("api_error_status")
            message = str(data.get("result") or proc.stderr)[:200]
            if status in (408, 409, 429, 500, 502, 503, 504, 529) or "rate limit" in message.lower() or "overloaded" in message.lower():
                raise CliRetryableError(f"헤드리스 호출 오류 {status}: {message}")
            raise CliError(f"헤드리스 호출 오류 {status}: {message}")

        used = set((data.get("modelUsage") or {}).keys())
        if used - {model}:
            raise CliError(f"요청한 모델({model}) 말고 다른 모델이 쓰였어요: {sorted(used - {model})}")

        if schema is not None:
            if data.get("structured_output") is None:
                raise CliRetryableError(f"헤드리스 응답에 structured_output이 없어요: {str(data.get('result'))[:150]}")
            text = json.dumps(data["structured_output"], ensure_ascii=False)
            stop = "end_turn"  # 구조화 출력은 내부적으로 도구 호출로 끝나므로 정상 종료로 본다
        else:
            text = str(data.get("result") or "")
            stop = data.get("stop_reason") or "end_turn"
        u = data.get("usage") or {}
        usage = _Usage(u.get("input_tokens", 0), u.get("output_tokens", 0),
                       u.get("cache_creation_input_tokens", 0) or 0, u.get("cache_read_input_tokens", 0) or 0)
        return _Response(content=[_Block("text", text)], usage=usage, stop_reason=stop, model=model,
                         cost_usd=data.get("total_cost_usd"), raw=data)


def make_client():
    """설정(config.BACKEND)에 맞는 호출 객체를 만든다. 'cli'는 Claude Code 헤드리스, 'api'는 Anthropic API 키."""
    if config.BACKEND == "cli":
        return CliClient()
    if config.BACKEND == "api":
        return anthropic.Anthropic(max_retries=3)
    raise ValueError(f"config.BACKEND는 'cli' 또는 'api'여야 해요 (현재 '{config.BACKEND}')")
