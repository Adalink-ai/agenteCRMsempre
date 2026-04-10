import argparse
import json
import os
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest

from dotenv import load_dotenv


def _parse_sse_payload(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        clean = line.strip()
        if not clean.startswith("data:"):
            continue
        data_part = clean[5:].strip()
        if not data_part:
            continue
        try:
            parsed = json.loads(data_part)
            if isinstance(parsed, dict):
                events.append(parsed)
        except Exception:
            continue
    return events


class StreamableHttpMCPClient:
    def __init__(self, url: str) -> None:
        self.url = url
        self.session_id = ""

    def _post(
        self,
        payload: dict[str, Any],
        include_session: bool = True,
        allow_empty_response: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if include_session and self.session_id:
            headers["mcp-session-id"] = self.session_id

        req = urlrequest.Request(self.url, data=body, headers=headers, method="POST")

        try:
            with urlrequest.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                content_type = resp.headers.get("content-type", "")
                if resp.headers.get("mcp-session-id"):
                    self.session_id = str(resp.headers.get("mcp-session-id"))
                meta = {
                    "status": resp.status,
                    "content_type": content_type,
                    "session_id": self.session_id,
                }
        except urlerror.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            meta = {
                "status": exc.code,
                "content_type": exc.headers.get("content-type", "") if exc.headers else "",
                "session_id": self.session_id,
            }
            raise RuntimeError(f"HTTP {exc.code}: {raw}")

        if "text/event-stream" in meta["content_type"]:
            events = _parse_sse_payload(raw)
            if events:
                return events[-1], meta

        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed, meta
        except Exception:
            pass

        if allow_empty_response and not raw.strip():
            return {}, meta

        raise RuntimeError(f"Resposta invalida do servidor MCP: {raw}")

    def initialize(self) -> dict[str, Any]:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {
                    "name": "agentecrm-mcp-tester",
                    "version": "0.1.0",
                },
            },
        }
        response, _ = self._post(payload, include_session=False)
        return response

    def initialized(self) -> None:
        payload = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        }
        self._post(payload, allow_empty_response=True)

    def tools_list(self) -> dict[str, Any]:
        payload = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        }
        response, _ = self._post(payload)
        return response

    def tools_call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": arguments,
            },
        }
        response, _ = self._post(payload)
        return response


def main() -> None:
    load_dotenv(override=True)
    parser = argparse.ArgumentParser(description="Testa MCP Streamable HTTP")
    parser.add_argument("--url", default=os.getenv("CRM_MCP_URL", ""), help="URL MCP Streamable HTTP")
    parser.add_argument("--tool", default="", help="Nome da tool para testar")
    parser.add_argument(
        "--args",
        default="{}",
        help='JSON de argumentos da tool (ex: {"numero":"5511933851277"})',
    )
    parser.add_argument(
        "--skip-tools-list",
        action="store_true",
        help="Nao executa tools/list (mais rapido para testar tools/call)",
    )
    args = parser.parse_args()

    if not args.url:
        raise SystemExit("Defina --url ou CRM_MCP_URL no .env")

    client = StreamableHttpMCPClient(args.url)

    print("[1/4] initialize")
    init_response = client.initialize()
    print(json.dumps(init_response, ensure_ascii=False, indent=2))

    print("[2/4] notifications/initialized")
    client.initialized()
    print("ok")

    if not args.skip_tools_list:
        print("[3/4] tools/list")
        tools_response = client.tools_list()
        print(json.dumps(tools_response, ensure_ascii=False, indent=2))

    if args.tool:
        print("[4/4] tools/call" if not args.skip_tools_list else "[3/3] tools/call")
        try:
            tool_args = json.loads(args.args)
        except Exception as exc:
            raise SystemExit(f"--args invalido: {exc}")
        call_response = client.tools_call(args.tool, tool_args if isinstance(tool_args, dict) else {})
        print(json.dumps(call_response, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
