"""Call the FlowSmith MCP server over stdio."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from mcp import Client, Implementation
from mcp.client.stdio import StdioServerParameters

from flowsmith import __version__


class ToolError(RuntimeError):
    pass


def unwrap_error(exc: BaseException) -> BaseException:
    """Return the real error inside an MCP ``TaskGroup`` ExceptionGroup.

    anyio wraps the error that left ``async with`` the client as
    ``ExceptionGroup: unhandled errors in a TaskGroup``. Callers log that
    inner error, not the group.
    """
    current = exc
    seen: set[int] = set()
    while isinstance(current, BaseExceptionGroup) and id(current) not in seen:
        seen.add(id(current))
        chosen: BaseException | None = None
        for item in current.exceptions:
            nested = unwrap_error(item) if isinstance(item, BaseExceptionGroup) else item
            if type(nested).__name__ == "CancelledError":
                continue
            chosen = nested
            break
        if chosen is None:
            break
        current = chosen
    return current


def tool_text(result: object) -> str:
    is_error = bool(getattr(result, "is_error", False) or getattr(result, "isError", False))
    parts: list[str] = []
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            parts.append(text)
    text = "\n".join(parts).strip()
    if is_error:
        raise ToolError(text or "tool call failed")
    return text


class WorkspaceClient:
    """One stdio session. The harness never calls filesystem or pytest except through this."""

    def __init__(self, workspace: Path, policy_path: Path) -> None:
        self.workspace = workspace
        self.policy_path = policy_path
        self._client: Client | None = None

    async def __aenter__(self) -> WorkspaceClient:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "flowsmith.mcp_server"],
            cwd=str(self.workspace),
            env={
                "FLOWSMITH_WORKSPACE": str(self.workspace),
                "FLOWSMITH_POLICY": str(self.policy_path),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        self._client = Client(
            params,
            client_info=Implementation(name="flowsmith", version=__version__),
            read_timeout_seconds=180,
        )
        await self._client.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: object,
    ) -> None:
        if self._client is None:
            return
        try:
            await self._client.__aexit__(exc_type, exc, tb)
        except BaseException as exit_exc:
            root = unwrap_error(exit_exc)
            self._client = None
            if isinstance(root, (KeyboardInterrupt, SystemExit)):
                raise
            raise root from exit_exc
        finally:
            self._client = None

    async def call(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        if self._client is None:
            raise RuntimeError("MCP client is not open")
        try:
            result = await self._client.call_tool(name, arguments or {})
        except BaseException as exc:
            root = unwrap_error(exc)
            if isinstance(root, (KeyboardInterrupt, SystemExit)):
                raise
            raise ToolError(f"{type(root).__name__}: {root}") from exc
        return tool_text(result)
