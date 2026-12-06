"""Behavioral tests for the maidrunner.dev MCP endpoint (/api/mcp).

The endpoint is a hand-written, stateless handler for the JSON subset of
Streamable HTTP MCP with no runtime dependency. These tests send Web
Requests to the handler in Node, check the request guards and the JSON-RPC
answers, load the Vercel entry module the way the platform does, and connect
the official MCP SDK client to prove a real client can list and call the
tools.
"""

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "support" / "mcp_harness.mjs"
SDK_CLIENT = ROOT / "tests" / "support" / "mcp_sdk_client.mjs"
PUBLISHED = ROOT / "website" / "agents" / "benchmarks.json"
URL = "https://maidrunner.dev/api/mcp"
JSON_HEADERS = {"content-type": "application/json"}
TOOL_NAMES = ["get_maid_benchmarks", "recommend_benchmark_config"]


def _run(run_id: str, model: str, composite: float | None, rank: int | None) -> dict:
    completed = composite is not None
    return {
        "id": run_id,
        "model": model,
        "family": "claude",
        "client": "Claude Code",
        "effort": run_id.rsplit("-", 1)[1],
        "status": "completed" if completed else "timed-out",
        "review": "ready" if completed else "none",
        "completed": completed,
        "acceptance_passed": 2,
        "acceptance_total": 2,
        "robustness_passed": 2,
        "robustness_total": 2,
        "checks_passed": 4,
        "checks_total": 4,
        "missed_checks": [],
        "active_seconds": 600.0,
        "fresh_tokens": 100000,
        "fresh_tokens_lower_bound": False,
        "usd": 2.5,
        "quota": {"five_hour_pp": None, "weekly_pp": None},
        "recorded_at": "2026-12-01T00:00:00Z",
        "composite_score": composite,
        "composite_rank": rank,
        "notes": [],
    }


def _document() -> dict:
    return {
        "$schema": "https://maidrunner.dev/agents/benchmarks.schema.json",
        "schema_version": "1",
        "updated_at": "2026-12-03",
        "urls": {"page": "https://maidrunner.dev/benchmarks/"},
        "runs": [
            _run("alpha-low", "Model Alpha", 97.67, 1),
            _run("alpha-medium", "Model Alpha", 87.7, 2),
            _run("alpha-high", "Model Alpha", None, None),
        ],
        "best_by_model": [],
        "caveats": ["One run per configuration on one task."],
    }


def _rpc(method: str, params: dict | None = None, request_id: object = 1) -> str:
    message: dict = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params is not None:
        message["params"] = params
    return json.dumps(message)


def _post(body: str, **overrides: object) -> dict:
    return {
        "method": "POST",
        "url": URL,
        "headers": dict(JSON_HEADERS),
        "body": body,
        **overrides,
    }


def _send(
    requests: list[dict],
    *,
    target: str = "handler",
    allow_localhost: bool = False,
    env: dict[str, str] | None = None,
) -> list[dict]:
    spec = {
        "target": target,
        "benchmarks": _document(),
        "allowedHosts": ["maidrunner.dev"],
        "allowLocalhost": allow_localhost,
        "requests": requests,
    }
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in ("VERCEL_URL", "VERCEL_BRANCH_URL")
    }
    environment.update(env or {})
    completed = subprocess.run(
        ["node", str(HARNESS)],
        input=json.dumps(spec),
        capture_output=True,
        text=True,
        timeout=60,
        cwd=ROOT,
        env=environment,
    )
    assert completed.returncode == 0, completed.stderr
    responses = json.loads(completed.stdout)
    for response in responses:
        response["json"] = json.loads(response["body"]) if response["body"] else None
    return responses


def _result(response: dict) -> dict:
    assert response["status"] == 200, response
    assert response["headers"]["content-type"].startswith("application/json")
    assert response["json"]["jsonrpc"] == "2.0"
    assert "error" not in response["json"], response["json"]
    return response["json"]["result"]


def _initialize(version: str) -> str:
    return _rpc(
        "initialize",
        {
            "protocolVersion": version,
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1"},
        },
    )


# --------------------------------------------------------------------------
# Protocol


def test_initialize_negotiates_protocol_and_names_the_server() -> None:
    versions = ["2025-11-25", "2025-06-18", "2025-03-26"]

    responses = _send([_post(_initialize(version)) for version in versions])

    for version, response in zip(versions, responses):
        result = _result(response)
        assert result["protocolVersion"] == version
        assert result["capabilities"] == {"tools": {}}
        assert result["serverInfo"]["name"]
        assert result["serverInfo"]["version"]
        assert response["json"]["id"] == 1
        assert "mcp-session-id" not in response["headers"]


def test_initialize_falls_back_to_latest_for_an_unknown_version() -> None:
    responses = _send([_post(_initialize("1999-01-01"))])

    assert _result(responses[0])["protocolVersion"] == "2025-11-25"


def test_notification_is_accepted_without_a_body() -> None:
    responses = _send([_post(_rpc("notifications/initialized", request_id=None))])

    assert responses[0]["status"] == 202
    assert responses[0]["body"] == ""


def test_ping_returns_an_empty_result() -> None:
    responses = _send([_post(_rpc("ping", request_id="abc"))])

    assert _result(responses[0]) == {}
    assert responses[0]["json"]["id"] == "abc"


def test_tools_list_returns_both_read_only_tools() -> None:
    responses = _send([_post(_rpc("tools/list"))])

    tools = _result(responses[0])["tools"]
    assert [tool["name"] for tool in tools] == TOOL_NAMES
    for tool in tools:
        assert tool["title"]
        assert tool["description"]
        assert tool["inputSchema"]["type"] == "object"
        assert tool["annotations"] == {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        }
    recommend = tools[1]["inputSchema"]["properties"]
    assert sorted(recommend) == ["family", "model", "priority"]


def test_tools_call_returns_structured_and_text_content() -> None:
    responses = _send(
        [
            _post(_rpc("tools/call", {"name": "get_maid_benchmarks", "arguments": {}})),
            _post(
                _rpc(
                    "tools/call",
                    {
                        "name": "recommend_benchmark_config",
                        "arguments": {"model": "alpha"},
                    },
                )
            ),
            # `arguments` may be omitted for a tool without required input.
            _post(_rpc("tools/call", {"name": "get_maid_benchmarks"})),
        ]
    )

    document = _result(responses[0])
    assert document["structuredContent"] == _document()
    assert document["isError"] is False
    assert [item["type"] for item in document["content"]] == ["text"]
    assert json.loads(document["content"][0]["text"]) == _document()
    recommendation = _result(responses[1])
    assert recommendation["structuredContent"]["recommendation"]["id"] == "alpha-low"
    assert (
        json.loads(recommendation["content"][0]["text"])
        == recommendation["structuredContent"]
    )
    assert [
        run["id"] for run in recommendation["structuredContent"]["not_completed"]
    ] == ["alpha-high"]
    assert _result(responses[2])["structuredContent"] == _document()


def test_tools_call_reports_invalid_arguments_as_tool_error() -> None:
    responses = _send(
        [
            _post(
                _rpc(
                    "tools/call",
                    {
                        "name": "recommend_benchmark_config",
                        "arguments": {"priority": "vibes"},
                    },
                )
            )
        ]
    )

    result = _result(responses[0])
    assert result["isError"] is True
    assert "priority" in result["content"][0]["text"]
    assert "structuredContent" not in result


def test_unknown_tool_and_method_return_json_rpc_errors() -> None:
    responses = _send(
        [
            _post(_rpc("tools/call", {"name": "delete_everything", "arguments": {}})),
            _post(_rpc("resources/list", request_id=7)),
            _post(_rpc("tools/call", {"arguments": {}})),
            _post(
                _rpc("tools/call", {"name": "get_maid_benchmarks", "arguments": None})
            ),
        ]
    )

    # Well-formed requests get HTTP 200 with a JSON-RPC error object.
    assert [response["status"] for response in responses] == [200] * 4
    unknown_tool, unknown_method, missing_name, null_arguments = (
        r["json"] for r in responses
    )
    assert null_arguments["error"]["code"] == -32602
    assert unknown_tool["error"]["code"] == -32602
    assert "delete_everything" in unknown_tool["error"]["message"]
    assert unknown_method["error"]["code"] == -32601
    assert unknown_method["id"] == 7
    assert missing_name["error"]["code"] == -32602
    for response in responses:
        assert "result" not in response["json"]


# --------------------------------------------------------------------------
# Request guards


def test_rejects_disallowed_host_and_origin() -> None:
    body = _rpc("tools/list")
    responses = _send(
        [
            _post(body, url="https://evil.example/api/mcp"),
            _post(body, headers={**JSON_HEADERS, "host": "evil.example"}),
            _post(body, headers={**JSON_HEADERS, "origin": "https://evil.example"}),
            _post(body, headers={**JSON_HEADERS, "origin": "http://maidrunner.dev"}),
            _post(body, headers={**JSON_HEADERS, "origin": "https://maidrunner.dev"}),
            _post(body, url="http://127.0.0.1:9101/api/mcp"),
        ]
    )
    local = _send(
        [
            _post(body, url="http://127.0.0.1:9101/api/mcp"),
            _post(
                body,
                url="http://localhost:9101/api/mcp",
                headers={**JSON_HEADERS, "origin": "http://localhost:9101"},
            ),
        ],
        allow_localhost=True,
    )

    assert [response["status"] for response in responses] == [
        421,
        421,
        403,
        403,
        200,
        421,
    ]
    for response in responses[:4]:
        assert response["json"]["error"]["message"]
        assert "result" not in response["json"]
    assert [response["status"] for response in local] == [200, 200]


def test_rejects_non_post_wrong_content_type_and_oversized_body() -> None:
    body = _rpc("tools/list")
    padding = "x" * (64 * 1024)
    oversized = _rpc(
        "tools/call", {"name": "get_maid_benchmarks", "arguments": {"p": padding}}
    )
    responses = _send(
        [
            {"method": "GET", "url": URL, "headers": {}},
            {"method": "DELETE", "url": URL, "headers": {}},
            _post(body, headers={"content-type": "text/plain"}),
            _post(body, headers={"content-type": "application/json; charset=utf-8"}),
            _post(oversized),
        ]
    )

    assert [response["status"] for response in responses] == [405, 405, 415, 200, 413]
    assert responses[0]["headers"]["allow"] == "POST"
    assert responses[1]["headers"]["allow"] == "POST"
    for response in (responses[0], responses[1], responses[2], responses[4]):
        assert response["json"]["jsonrpc"] == "2.0"
        assert response["json"]["error"]["message"]


def test_rejects_invalid_json_batches_and_non_requests() -> None:
    responses = _send(
        [
            _post("{not json"),
            _post(json.dumps([json.loads(_rpc("ping"))])),
            _post(json.dumps({"jsonrpc": "1.0", "id": 1, "method": "ping"})),
            _post(json.dumps({"jsonrpc": "2.0", "id": 1})),
            _post(json.dumps("ping")),
        ]
    )

    assert [response["status"] for response in responses] == [400] * 5
    codes = [response["json"]["error"]["code"] for response in responses]
    assert codes == [-32700, -32600, -32600, -32600, -32600]


def test_every_response_is_no_store() -> None:
    responses = _send(
        [
            _post(_rpc("tools/list")),
            _post(_rpc("notifications/initialized", request_id=None)),
            _post("{not json"),
            {"method": "GET", "url": URL, "headers": {}},
            _post(_rpc("tools/list"), url="https://evil.example/api/mcp"),
        ]
    )

    assert [response["status"] for response in responses] == [200, 202, 400, 405, 421]
    for response in responses:
        assert response["headers"]["cache-control"] == "no-store"


# --------------------------------------------------------------------------
# Deployment entry and interoperability


def test_vercel_entry_serves_the_published_document_for_production_and_preview_hosts() -> (
    None
):
    published = json.loads(PUBLISHED.read_text(encoding="utf-8"))
    call = _rpc("tools/call", {"name": "get_maid_benchmarks", "arguments": {}})
    preview = "maid-runner-git-feature-team.vercel.app"
    requests = [
        _post(call),
        _post(call, url=f"https://{preview}/api/mcp"),
        _post(call, url="https://other-project.vercel.app/api/mcp"),
        _post(call, url="http://127.0.0.1:9101/api/mcp"),
        _post(call, url="https://maid-runner-abc123.vercel.app/api/mcp"),
    ]

    production = _send(requests, target="entry")
    with_preview = _send(
        requests,
        target="entry",
        env={
            "VERCEL_URL": "maid-runner-abc123.vercel.app",
            "VERCEL_BRANCH_URL": preview,
        },
    )

    assert [response["status"] for response in production] == [
        200,
        421,
        421,
        421,
        421,
    ]
    assert [response["status"] for response in with_preview] == [
        200,
        200,
        421,
        421,
        200,
    ]
    assert _result(production[0])["structuredContent"] == published
    assert _result(with_preview[1])["structuredContent"] == published


def test_official_sdk_client_lists_and_calls_the_tools() -> None:
    spec = {
        "benchmarks": _document(),
        "calls": [
            {"name": "get_maid_benchmarks", "arguments": {}},
            {"name": "recommend_benchmark_config", "arguments": {"model": "alpha"}},
            {"name": "recommend_benchmark_config", "arguments": {"priority": "vibes"}},
        ],
    }

    completed = subprocess.run(
        ["node", str(SDK_CLIENT)],
        input=json.dumps(spec),
        capture_output=True,
        text=True,
        timeout=120,
        cwd=ROOT,
    )

    assert completed.returncode == 0, completed.stderr
    session = json.loads(completed.stdout)
    assert session["server"]["name"]
    assert [tool["name"] for tool in session["tools"]] == TOOL_NAMES
    document, recommendation, invalid = session["calls"]
    assert document["structuredContent"] == _document()
    assert recommendation["structuredContent"]["recommendation"]["id"] == "alpha-low"
    assert invalid["isError"] is True


def test_sdk_stays_a_dev_dependency_and_out_of_server_code() -> None:
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    server_files = [
        ROOT / "api" / "mcp.mjs",
        ROOT / "server" / "mcp-handler.mjs",
        ROOT / "website" / "agent-tools.js",
    ]

    assert "@modelcontextprotocol/sdk" in package["devDependencies"]
    assert package.get("dependencies", {}) == {}
    for path in server_files:
        source = path.read_text(encoding="utf-8")
        assert "@modelcontextprotocol" not in source, path.name
        assert "node_modules" not in source, path.name
        if path.name != "mcp.mjs":
            assert "process.env" not in source, path.name
