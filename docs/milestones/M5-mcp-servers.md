# Milestone 5: MCP servers

> **Goal:** move the agent's tools behind the **Model Context Protocol**, so any MCP client
> (our agent, Claude Desktop, Claude Code, an IDE) can use the same read-only
> investigation tools, and switch the agent between in-process and MCP tools with one flag.
> **Status:** done 2026-12-17. Live: same fault, `--tools=mcp` and `--tools=local` both
> diagnosed correctly. MCP overhead: <1 ms per tool call, ~0.9 s startup.

## 1. What was built, in one paragraph

Two **read-only MCP servers**: `oncall-observability` (health, metrics, logs, traces) and
`oncall-deploys` (deploy history). Both are built by one function that wraps the
**existing** `ToolRegistry`, so descriptions, JSON Schemas, validation and error messages
are byte-for-byte the same as local mode. On the agent side, `McpToolRegistry` starts the
servers as subprocesses, lists their tools, and offers the same `specs()` / `call_all()`
interface as the local registry. The agent loop doesn't change; it depends on a small
`ToolSource` protocol. `--tools local|mcp` on `agent.investigate` and `eval.run` picks
the mode.

## 2. Concepts, explained

### 2.1 What MCP is
**MCP (Model Context Protocol)** is an open standard for connecting AI applications to tools
and data. Before MCP, every AI app had its own plugin format; with MCP, a tool server is
written once and any compliant client can use it. Think of it like **LSP** (the Language
Server Protocol, which lets one Java language server work in VS Code, IntelliJ and vim),
but for AI tools.

Three roles:
- **Host:** the app the user runs (Claude Desktop, our `agent.investigate` CLI).
- **Client:** the connection the host keeps to one server (one per server).
- **Server:** a process exposing **tools** (functions the model can call), and optionally
  **resources** (readable data) and **prompts** (templates). We use tools only.

The wire format is **JSON-RPC 2.0** (request/response messages with ids). It runs over a
**transport**: **stdio** (the client starts the server as a subprocess and they talk over
its stdin/stdout; one client per process) or **Streamable HTTP** (a long-running server
that many clients can share, with auth).

```mermaid
sequenceDiagram
    participant H as Agent (host + MCP client)
    participant S as oncall-observability (MCP server, subprocess)
    participant P as Prometheus
    H->>S: spawn: python -m mcp_servers.observability
    H->>S: initialize {protocolVersion, capabilities}
    S-->>H: {serverInfo, capabilities: {tools}, instructions}
    H->>S: tools/list
    S-->>H: [{name: get_service_health, description, inputSchema, annotations: {readOnlyHint: true}}, ...]
    Note over H: specs go to the LLM exactly as in local mode
    H->>S: tools/call {name: get_service_health, arguments: {service: order-service}}
    S->>P: 9 PromQL queries (in parallel)
    P-->>S: results
    S-->>H: {content: [{type: text, text: "order-service: UP ..."}], isError: false}
    Note over H,S: on exit the client closes stdin and the server process ends
```

### 2.2 MCP tools vs "function calling"
They solve different halves of the problem:
- **Function calling** (M3) is between the **LLM and our code**: the model sees tool specs
  and *asks* for a call.
- **MCP** is between **our code and the tool's implementation**: where the tool runs, and
  how anyone discovers and calls it.

The LLM never talks MCP. It sees the same ToolSpecs either way. That is why the agent loop
didn't change.

### 2.3 Why bother, if the tools already worked in-process?
- **Reuse:** the same servers work in Claude Desktop or Claude Code. A human on call can ask
  their own assistant "what's wrong with order-service?" using exactly the tools the agent
  uses (config in `mcp_servers/README.md`).
- **Isolation and least privilege:** a server process holds the backend credentials and
  network access. The agent process only needs to start it. A server can be owned by
  another team, written in another language (e.g. the Java team could ship one), and
  deployed separately.
- **A safety boundary for M6:** read-only tools live in these servers. Write actions
  (restart, rollback) will live in a *separate* `remediation` server behind approval. The
  split is visible in config: "this client can only read".
- **Tool annotations:** every tool says `readOnlyHint: true, destructiveHint: false`, so
  clients can auto-approve them while asking a human before destructive ones.

### 2.4 Costs, measured
| | local | mcp (stdio) |
|---|---|---|
| Startup | 0 | ~0.9 s (2 Python subprocesses) |
| get_recent_deploys (median of 30) | 0.1 ms | 0.9 ms |
| get_service_health (median of 30, real Prometheus) | 18.1 ms | 19.0 ms |

Under 1 ms per call against 2–10 s per LLM step: negligible. The real costs are
operational: processes to start and supervise, and errors that can now come from the
transport (handled: they become `Error: MCP call ... failed` text, like any tool error).

## 3. Architecture

```mermaid
flowchart LR
    subgraph AGENT["agent process"]
        LOOP["agent.py loop<br/>(depends on ToolSource)"]
        LOOP -->|"--tools local"| LR["ToolRegistry<br/>(tools in-process)"]
        LOOP -->|"--tools mcp"| MR["McpToolRegistry<br/>(mcp.Client per server)"]
    end
    MR <-->|"JSON-RPC over stdio"| OBS
    MR <-->|"JSON-RPC over stdio"| DEP
    subgraph OBS["oncall-observability (subprocess)"]
        R1["ToolRegistry: health, traces,<br/>logs, metrics"]
    end
    subgraph DEP["oncall-deploys (subprocess)"]
        R2["ToolRegistry: recent deploys"]
    end
    CD["Claude Desktop / Claude Code<br/>(any MCP client)"] <-->|same servers| OBS
    LR & R1 --> PR[(Prometheus)] & LK[(Loki)] & JG[(Jaeger)]
    LR & R2 --> DH[(deploy history)]
```

## 4. File walkthrough

| File | What it does | What breaks if you remove it |
|---|---|---|
| `mcp_servers/common.py` | `build_server(name, instructions, tools)`: a low-level MCP `Server` whose `tools/list` and `tools/call` handlers delegate to a `ToolRegistry`. Lifespan = one HTTP client per connection. `serve_stdio()` | No servers |
| `mcp_servers/observability/` | `create_server()` with the 4 observability tools; `__main__` runs it over stdio | — |
| `mcp_servers/deploys/` | Same, with get_recent_deploys (reads `DEPLOY_HISTORY_PATH`) | — |
| `agent/tools/mcp_client.py` | `McpToolRegistry`: connects to each server, maps tool → client, `specs()`/`call_all()` like local; never raises; `stdio_servers(settings)` passes URLs and the deploy-log path as env vars | No `--tools=mcp` |
| `agent/tools/registry.py` | + `ToolSource` protocol: what the loop needs (`specs`, `call_all`) | The loop would be tied to one implementation |
| `agent/tools/sources.py` | `open_tools("local"|"mcp", settings, http)`: one place that picks the mode | Duplicate if/else in CLI and eval |
| `agent/investigate.py`, `eval/run.py` | `--tools local|mcp`; eval rows record `tools` | — |
| `mcp_servers/README.md` | Client config for Claude Desktop / Code (verified from another directory) | — |
| `tests/test_mcp.py` | Spec parity, result parity (incl. errors), read-only annotations, full agent run over MCP, real stdio subprocess | — |

## 5. How to run

```bash
make up
make inject F=wrong_payment_url ARGS=--keep
make investigate A=HighErrorRate S=gateway-service ARGS=--tools=mcp
make investigate A=HighErrorRate S=gateway-service              # local, to compare
make inject F=wrong_payment_url ARGS=--undo

# Talk to a server by hand with the official inspector (needs Node):
npx @modelcontextprotocol/inspector uv run python -m mcp_servers.observability
```

## 6. Verification (2026-12-17)

- `make test`: 106 passed. The new MCP tests show identical specs and identical results
  (including invalid-argument and unknown-tool errors) between modes, and a real stdio
  subprocess round trip.
- Live, `wrong_payment_url` fault: `--tools=mcp` → order-service / config_error in 4 steps;
  `--tools=local` → same answer in 3 steps. (The MCP run's extra step was an invalid
  first submit, which is model variance.)
- The documented client config was launched from another directory with `uv --directory`:
  both servers answered `tools/list` and a real `tools/call`.
- **Not done:** a full eval with `--tools=mcp`. The Groq judge's daily cap was used up by
  M4. Since specs and results are identical by test, a difference would only come from
  model variance; run `uv run python -m eval.run --name flash-lite-mcp --tools mcp`
  when quota allows, and compare with `eval.report`.

## 7. Try this to learn

1. Run the MCP Inspector (above) and call `search_logs` with a wrong argument. Look at the
   raw JSON-RPC and `isError: true`.
2. Add the config from `mcp_servers/README.md` to Claude Desktop, inject a fault, and ask
   it to investigate. That's a different host using your tools.
3. Kill the observability server process mid-investigation (`pkill -f mcp_servers.obs`).
   The agent gets `Error: MCP call ... failed` and carries on with the other tools.
4. Write a third server in 15 lines: a `get_alerts` tool that reads Prometheus
   `/api/v1/alerts`.

## 8. Interview questions this milestone prepares you for

- **"What is MCP and why use it?"** A JSON-RPC protocol for exposing tools to AI apps:
  write once, use from any client. Here it gives reuse (Claude Desktop), isolation (server
  processes own backend access), and a read/write boundary (read-only servers now, a
  separate approval-gated remediation server in M6).
- **"stdio or HTTP?"** stdio: zero setup, one process per client, no network surface. It's
  right for a local agent. HTTP: shared, long-running, needs auth. It's right if many
  agents or users share one server (e.g. in Kubernetes).
- **"How did you keep MCP and local mode equivalent?"** The server wraps the same registry
  object, and tests assert identical specs and results. The loop depends on a 2-method
  protocol.
- **"What does MCP cost?"** Measured: <1 ms per call, ~0.9 s startup. LLM steps take
  seconds, so it's negligible. The real cost is operational.
- **"Read-only how?"** Only read tools are registered, and they carry `readOnlyHint`. Write
  actions will be a separate server and a separate trust decision.

## 9. Decisions made in this milestone

[`docs/DECISIONS.md`](../DECISIONS.md), entries D-047 to D-050.
