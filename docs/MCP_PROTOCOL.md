# PatchProof MCP Protocol (`patchproof mcp`)

PatchProof exposes a built-in Model Context Protocol (MCP) server over standard I/O (`stdin`/`stdout`) using JSON-RPC 2.0.

## Starting the Server

```bash
patchproof mcp
```

## Transport

- **Protocol:** JSON-RPC 2.0 over `stdio` (newline-delimited JSON messages).
- **Capabilities:** Exposes PatchProof verification, certificate inspection, and sandbox diagnostics to MCP-compatible IDEs and coding agents.

## Example Request / Response

```json
{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "client", "version": "1.0"}}}
```

```json
{"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2024-11-05", "serverInfo": {"name": "patchproof", "version": "0.4.2"}}}
```
