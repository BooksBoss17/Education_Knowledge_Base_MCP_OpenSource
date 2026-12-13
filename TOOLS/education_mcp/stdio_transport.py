"""MCP newline transport shared by the basic and full Windows installations."""
import json
import threading


def serve_stdio(service, tools, server_info, instructions, receivers, incoming, outgoing):
    """MCP JSON-RPC newline framing; stdout contains protocol messages only."""
    output_lock = threading.Lock()
    def reply(response):
        with output_lock:
            outgoing.write(json.dumps(response, ensure_ascii=False) + "\n")
            outgoing.flush()
    try:
        initialized = False
        for line in incoming:
            request = None
            try:
                request = json.loads(line)
                if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                    raise ValueError("Invalid JSON-RPC request")
                if "id" not in request and request.get("method") == "notifications/cancelled":
                    receivers.cancel(request.get("params", {}).get("requestId"))
                if "id" not in request:
                    continue
                method = request.get("method")
                params = request.get("params", {})
                if method == "initialize":
                    version = params.get("protocolVersion")
                    if version not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
                        version = "2024-11-05"
                    result = dict(protocolVersion=version, capabilities={"tools": {}},
                                  serverInfo=server_info, instructions=instructions())
                    initialized = True
                elif method == "ping":
                    result = {}
                elif not initialized:
                    raise ValueError("Initialize before using tools")
                elif method == "tools/list":
                    result = {"tools": tools}
                elif method == "tools/call":
                    try:
                        name, args = params["name"], params.get("arguments", {})
                        if ((name == "studio_session_receive" and args.get("timeout", 20) != 0)
                                or (name == "studio_import" and "paths" in args)):
                            receivers.start(request["id"], lambda n=name, a=args: service.call(n, a), reply)
                            continue
                        result = service.call(name, args)
                    except Exception as exc:
                        result = {"isError": True, "content": [{"type": "text", "text": type(exc).__name__ + ": " + str(exc)}]}
                else:
                    reply(dict(jsonrpc="2.0", id=request["id"], error=dict(code=-32601, message="Method not found")))
                    continue
                response = dict(jsonrpc="2.0", id=request["id"], result=result)
            except Exception as exc:
                response = dict(jsonrpc="2.0", id=request.get("id") if isinstance(request, dict) else None,
                                error=dict(code=-32700 if isinstance(exc, json.JSONDecodeError) else -32600, message=str(exc)))
            reply(response)
    finally:
        receivers.close()
