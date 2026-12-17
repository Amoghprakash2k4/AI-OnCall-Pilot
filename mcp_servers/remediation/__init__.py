"""MCP server: remediation actions (restart, rollback), guarded by policy and approval.

    uv run python -m mcp_servers.remediation          # speaks MCP over stdin/stdout

A SEPARATE server from the read-only ones (D-048): a client that should only read is
simply not configured with this one. Tools are annotated destructive, so MCP clients
ask before calling them; the server additionally refuses anything not approved.
"""

from pydantic import BaseModel, Field

from agent.models import RemediableService
from agent.store import Store
from agent.tools.base import Tool, ToolContext, ToolError
from mcp_servers.common import DESTRUCTIVE, build_server
from mcp_servers.remediation import actions
from mcp_servers.remediation.guard import Denied, Remediator, load_policy


class RemediationInput(BaseModel):
    service: RemediableService
    approval_id: str = Field(
        description="ID of a human-approved approval for exactly this "
        "action on this service (e.g. APR-1a2b3c4d5e)."
    )
    idempotency_key: str = Field(
        min_length=8,
        description="Unique per intended action. "
        "Retrying with the same key never runs the action twice.",
    )


def remediator(ctx: ToolContext) -> Remediator:
    async def execute(action: str, service: str) -> str:
        if action == "restart_service":
            return await actions.restart_service(service)
        if action == "rollback_deploy":
            return await actions.rollback_deploy(service, ctx.settings.deploy_history_path)
        raise ToolError(f"no executor for {action}")

    return Remediator(
        Store(ctx.settings.incident_db_path),
        load_policy(ctx.settings.remediation_policy_path),
        execute,
    )


async def _guarded(ctx: ToolContext, action: str, args: RemediationInput) -> str:
    try:
        return await remediator(ctx).run(
            action, args.service, args.approval_id, args.idempotency_key
        )
    except (Denied, actions.ActionError) as e:
        raise ToolError(str(e)) from e


async def restart_service(ctx: ToolContext, args: RemediationInput) -> str:
    """Restart a service's process (docker compose restart) and wait until it is healthy.
    Clears in-process problems: crashes, memory leaks, runaway threads, settings changed at
    runtime. Requires an approved approval_id; refused otherwise."""
    return await _guarded(ctx, "restart_service", args)


async def rollback_deploy(ctx: ToolContext, args: RemediationInput) -> str:
    """Undo the service's most recent deploy (version and config) and wait until it is
    healthy. Requires an approved approval_id; refused otherwise."""
    return await _guarded(ctx, "rollback_deploy", args)


TOOLS = [
    Tool("restart_service", RemediationInput, restart_service),
    Tool("rollback_deploy", RemediationInput, rollback_deploy),
]

INSTRUCTIONS = (
    "Remediation actions for the demo system. Every call needs a human-approved "
    "approval_id for exactly that action and service, and an idempotency_key. The server "
    "checks an allow-list and a rate limit, and records everything in an audit log."
)


def create_server(make_registry=None):
    return build_server("oncall-remediation", INSTRUCTIONS, TOOLS, make_registry, DESTRUCTIVE)
