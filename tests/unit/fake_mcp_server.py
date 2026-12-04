"""A tiny MCP stdio server used by test_rea_bridge.py (stands in for `rea-agents mcp`)."""
import json
import sys

TOOLS = [
    {"name": "inspect_artifact", "description": "Inspect a binary or application. Returns evidence.",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "binary_session", "description": "Open or close a native analysis session.",
     "inputSchema": {"type": "object", "properties": {"action": {"type": "string"}}}},
    {"name": "boom", "description": "Always fails.", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
    {"name": "slow", "description": "Never answers.", "inputSchema": {"type": "object"}},
    {"name": "analyze_function", "description": "Static analysis; keeps session state but changes nothing else.",
     "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": False, "destructiveHint": False}},
]


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        print("banner on stdout that is not JSON", flush=True)
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                                                      "serverInfo": {"name": "fake-rea", "version": "0.0.1"}}})
        send({"jsonrpc": "2.0", "id": 900, "method": "ping"})   # server -> client request must be answered
    elif method == "tools/list":
        if msg["params"].get("cursor") == "p2":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS[2:]}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS[:2], "nextCursor": "p2"}})
    elif method == "tools/call":
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        if name == "boom":
            send({"jsonrpc": "2.0", "id": mid, "result": {"isError": True, "content": [{"type": "text", "text": "target not found"}]}})
        elif name == "slow":
            pass
        else:
            rec = {"evidence_id": "ev-1", "echo": args}
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": json.dumps(rec)}], "structuredContent": rec}})
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown method"}})
