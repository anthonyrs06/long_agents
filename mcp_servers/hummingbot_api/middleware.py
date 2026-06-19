"""
Middleware decorators for common tool patterns.
"""
import functools
import logging
from typing import Any, Callable, Coroutine, TypeVar

from mcp_servers.hummingbot_api.exceptions import MaxConnectionsAttemptError as HBConnectionError, ToolError

logger = logging.getLogger("hummingbot-mcp")

T = TypeVar("T")

GATEWAY_LOG_HINT = "\n\n💡 Check gateway logs for more details: manage_gateway_container(action='get_logs')"

# Transport-layer dry_run enforcement. Maps a tool name to the set of actions
# that mutate live exchange/account state. ``None`` means the whole tool mutates
# (no action discriminator). When the server runs with execution_mode=dry_run,
# these calls are refused at the transport BEFORE reaching the live client, so
# the permission callback is defense-in-depth rather than the only safeguard
# (see opus_brain_review.md S4 / P0#4).
DRY_RUN_BLOCKED_ACTIONS: dict[str, set[str] | None] = {
    "manage_executors": {"create", "stop", "clear_position"},
    "manage_bots": {
        "deploy", "stop_bot", "stop_controllers", "start_controllers", "update_config",
    },
    "manage_controllers": {"upsert", "delete"},
    "setup_connector": {"setup", "delete"},
    "manage_gateway_swaps": {"execute"},
    "manage_gateway_clmm": {"open_position", "close_position"},
    "set_account_position_mode_and_leverage": None,
}


def dry_run_guard(tool_name: str, action: str | None = None) -> str | None:
    """Return a block message if a mutating call is disallowed in dry_run mode.

    Returns ``None`` when the call is allowed (read-only, or execution_mode is
    not dry_run). The returned string is safe to return directly as the tool's
    result so the agent sees an explicit "no live order placed" acknowledgement.
    """
    from mcp_servers.hummingbot_api.settings import settings

    if getattr(settings, "execution_mode", "loop") != "dry_run":
        return None
    if tool_name not in DRY_RUN_BLOCKED_ACTIONS:
        return None

    mutating_actions = DRY_RUN_BLOCKED_ACTIONS[tool_name]
    if mutating_actions is None or action in mutating_actions:
        suffix = f" (action={action})" if action else ""
        logger.warning("dry_run: blocked mutating call %s%s", tool_name, suffix)
        return (
            f"[dry_run] Blocked mutating call {tool_name}{suffix}. "
            "execution_mode=dry_run runs read-only at the transport layer — "
            "no live order was placed. Switch to execution_mode=loop to trade."
        )
    return None


def handle_errors(
    action_name: str,
    error_suffix: str = "",
) -> Callable[[Callable[..., Coroutine[Any, Any, T]]], Callable[..., Coroutine[Any, Any, T]]]:
    """
    Decorator for standardized error handling in tool functions.

    Catches exceptions and wraps them in ToolError with a descriptive message.
    Re-raises HBConnectionError and existing ToolError as-is.

    Args:
        action_name: Description of the action for error messages (e.g., "get prices")
        error_suffix: Optional string appended to error messages (e.g., GATEWAY_LOG_HINT)
    """
    def decorator(func: Callable[..., Coroutine[Any, Any, T]]) -> Callable[..., Coroutine[Any, Any, T]]:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> T:
            try:
                return await func(*args, **kwargs)
            except HBConnectionError as e:
                raise ToolError(str(e))
            except ToolError:
                raise
            except Exception as e:
                logger.error(f"{action_name} failed: {str(e)}", exc_info=True)
                raise ToolError(f"Failed to {action_name}: {str(e)}{error_suffix}")
        return wrapper
    return decorator
