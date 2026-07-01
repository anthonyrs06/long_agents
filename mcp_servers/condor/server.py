"""Condor MCP Server -- exposes Condor capabilities to AI agents.

Thin wrapper layer: tool registration + docstrings only.
All business logic lives in mcp_servers.condor.tools.*
"""

from mcp.server.fastmcp import FastMCP

from mcp_servers.condor.middleware import handle_errors
from mcp_servers.condor.tools import context, notes, notification, routines, servers, trading_agent

mcp = FastMCP("condor")


@mcp.tool()
@handle_errors("send notification")
async def send_notification(
    text: str,
    parse_mode: str = "Markdown",
) -> dict:
    """Send a Telegram message to the user.

    Args:
        text: Message text to send.
        parse_mode: Telegram parse mode ("Markdown" or "HTML"). Default: "Markdown".

    Returns:
        {"sent": true} on success, {"error": "..."} on failure.
    """
    return await notification.send_notification(text, parse_mode)


@mcp.tool()
@handle_errors("manage routines")
async def manage_routines(
    action: str,
    name: str | None = None,
    config: dict | None = None,
    strategy_id: str | None = None,
    code: str | None = None,
) -> dict:
    """Manage and run Condor routines (auto-discoverable Python scripts).

    Actions -- Discovery & Execution:
    - "list": List all available routines with name, description, type, and scope
    - "describe": Show config schema for a routine (requires name)
    - "run": Execute a one-shot routine and return its result (requires name, optional config)
    - "start": Start a continuous routine as a background task (requires name, optional config)
    - "stop": Stop a running routine instance (requires name=instance_id)
    - "list_instances": List all running/scheduled routine instances

    Actions -- Agent-Local Routine CRUD (requires strategy_id or CONDOR_AGENT_SLUG):
    - "create_routine": Create a new agent-local routine (requires name, code)
    - "read_routine": Read source code of a routine (requires name)
    - "edit_routine": Update an agent-local routine (requires name, code)
    - "delete_routine": Delete an agent-local routine (requires name)

    Agent-local routines live in trading_agents/{slug}/routines/ and are only
    visible to that strategy's agent. They follow the same pattern as global
    routines: a Config(BaseModel) class and an async run(config, context) function.

    Args:
        action: The action to perform.
        name: Routine name (required for all except list/list_instances). For "stop", pass the instance_id as name.
        config: Config overrides for run/start (optional, merged with defaults).
        strategy_id: Strategy ID for agent-local routine CRUD operations.
        code: Python source code for create_routine / edit_routine.

    Returns:
        Action-specific result dict.
    """
    return await routines.manage_routines(action, name, config, strategy_id, code)


@mcp.tool()
@handle_errors("manage servers")
async def manage_servers(
    action: str,
    name: str | None = None,
) -> dict:
    """Manage Hummingbot API servers (list, check status).

    Actions:
    - "list": List all accessible servers with permissions and active status
    - "status": Check if a server is online (optional name, defaults to active server)

    Args:
        action: The action to perform (list, status)
        name: Server name (optional for status)

    Returns:
        Action-specific result dict.
    """
    return await servers.manage_servers(action, name)


@mcp.tool()
@handle_errors("get user context")
async def get_user_context() -> dict:
    """Get the current user's context within Condor.

    Returns:
        A dict with:
        - active_server: Currently active Hummingbot server name
        - user_role: User's role (admin, user, pending, blocked)
        - is_admin: Whether the user is an admin
    """
    return await context.get_user_context()


# =============================================================================
# Trading Agent Tools (mostly local)
# =============================================================================


def _local_journal_read(params: dict) -> dict:
    from condor.trading_agent.journal import JournalManager
    from condor.trading_agent.engine import get_engine

    agent_id = params.get("agent_id", "")
    if not agent_id:
        return {"error": "agent_id is required"}

    engine = get_engine(agent_id)
    if engine:
        if engine.is_experiment:
            return {"content": "(experiment mode — no journal, results saved to dry_runs/)"}
        session_dir = engine.session_dir
        agent_dir = engine.strategy.agent_dir
    else:
        from condor.trading_agent.journal import resolve_agent_dirs
        session_dir, agent_dir = resolve_agent_dirs(agent_id)
    if not session_dir:
        return {"content": "(no journal available for this agent)"}
    jm = JournalManager(agent_id, session_dir=session_dir, agent_dir=agent_dir)

    section = params.get("section", "recent")
    max_entries = params.get("max_entries", 30)

    if section == "full":
        return {"content": jm.read_full()}
    elif section == "learnings":
        return {"content": jm.read_learnings()}
    elif section in ("state", "summary"):
        return {"content": jm.read_state()}
    elif section == "runs":
        runs = jm.list_runs(limit=max_entries)
        return {"runs": runs}
    elif section.startswith("run:"):
        try:
            tick_num = int(section.split(":", 1)[1])
        except (ValueError, IndexError):
            return {"error": "Invalid run format. Use 'run:N' where N is the tick number."}
        content = jm.read_run_snapshot(tick_num)
        if not content:
            return {"error": f"No run snapshot found for tick #{tick_num}"}
        return {"content": content}
    else:
        return {"content": jm.read_recent(max_entries=max_entries)}


def _local_journal_write(params: dict) -> dict:
    from condor.trading_agent.journal import JournalManager
    from condor.trading_agent.engine import get_engine

    agent_id = params.get("agent_id", "")
    if not agent_id:
        return {"error": "agent_id is required"}

    engine = get_engine(agent_id)
    if engine:
        session_dir = None if engine.is_experiment else engine.session_dir
        agent_dir = engine.strategy.agent_dir
    else:
        from condor.trading_agent.journal import resolve_agent_dirs
        session_dir, agent_dir = resolve_agent_dirs(agent_id)

    entry_type = params.get("entry_type", "action")
    text = params.get("text", "")
    if not text:
        return {"error": "text is required"}

    if not session_dir:
        # Experiments (dry_run/run_once) have no session journal, but
        # learnings live at the agent level and must persist.
        if agent_dir and entry_type == "learning":
            from condor.trading_agent.journal import append_learning_to_file
            append_learning_to_file(
                agent_dir / "learnings.md", text, params.get("category", "market")
            )
            return {"written": True}
        if agent_dir:
            return {
                "written": False,
                "note": "experiment mode — action/state entries are captured in the dry_runs/ snapshot",
            }
        return {"error": "no journal available for this agent"}

    jm = JournalManager(agent_id, session_dir=session_dir, agent_dir=agent_dir)

    if entry_type == "learning":
        category = params.get("category", "market")
        jm.append_learning(text, category=category)
    elif entry_type == "state":
        jm.write_state(text)
    else:
        tick = params.get("tick", 0)
        reasoning = params.get("reasoning", "")
        risk_note = params.get("risk_note", "")
        jm.append_action(tick, text, reasoning, risk_note)
    return {"written": True}


@mcp.tool()
async def trading_agent_journal_read(
    agent_id: str,
    section: str = "recent",
    max_entries: int = 30,
) -> dict:
    """Read the trading agent's journal.

    Args:
        agent_id: The trading agent instance ID.
        section: What to read:
                 "recent" (last 10 decisions from run snapshots),
                 "learnings" (all learnings, max 20),
                 "summary" (current status one-liner),
                 "state" (alias for summary),
                 "full" (entire journal),
                 "runs" (list recent run snapshots),
                 "run:N" (read specific run snapshot, e.g. "run:3").
        max_entries: Max entries for recent/runs (default 30).

    Returns:
        {"content": "<journal text>"} or {"runs": [...]} for runs listing.
    """
    return _local_journal_read(
        {"agent_id": agent_id, "section": section, "max_entries": max_entries}
    )


@mcp.tool()
async def trading_agent_journal_write(
    agent_id: str,
    entry_type: str,
    text: str,
    reasoning: str = "",
    risk_note: str = "",
    tick: int = 0,
    category: str = "",
) -> dict:
    """Write to the trading agent's journal. Keep entries SHORT (one line).

    Args:
        agent_id: The trading agent instance ID.
        entry_type: "action", "learning", or "state".
            - "action": What you did this tick (auto-trimmed to last 10).
            - "learning": A new insight. Duplicates are auto-filtered. Only write
              if this is genuinely new and not already in learnings (max 20).
            - "state": Overwrite the current state snapshot (e.g. price, position, grids).
        text: The entry content. Keep it to ONE short line.
        reasoning: One-sentence reasoning (for actions only).
        risk_note: Optional risk note (for actions only).
        tick: Current tick number (for actions only).
        category: Learning category: "market" (observations, patterns, volatility)
            or "execution" (errors, fills, timing). Only used when entry_type="learning".
            Defaults to "market".

    Returns:
        {"written": true}
    """
    return _local_journal_write({
        "agent_id": agent_id,
        "entry_type": entry_type,
        "text": text,
        "reasoning": reasoning,
        "risk_note": risk_note,
        "tick": tick,
        "category": category,
    })


def _local_manage_armed_entry(params: dict) -> dict:
    from condor.trading_agent.armed_entry import (
        DEFAULT_TTL_TICKS,
        ArmedEntry,
        clear_armed_entry,
        load_armed_entry,
        save_armed_entry,
    )
    from condor.trading_agent.engine import get_engine

    agent_id = params.get("agent_id", "")
    if not agent_id:
        return {"error": "agent_id is required"}

    engine = get_engine(agent_id)
    if engine:
        agent_dir = engine.strategy.agent_dir
        current_tick = engine.journal.tick_count if engine.journal else 0
    else:
        from condor.trading_agent.journal import resolve_agent_dirs
        _, agent_dir = resolve_agent_dirs(agent_id)
        current_tick = 0
    if not agent_dir:
        return {"error": "no agent directory available for this agent"}

    action = params.get("action", "status")

    if action == "status":
        e = load_armed_entry(agent_dir)
        return {"armed": e.model_dump() if e else None}

    if action == "disarm":
        return {"disarmed": clear_armed_entry(agent_dir)}

    if action == "arm":
        direction = params.get("direction")
        if direction not in ("long", "short"):
            return {"error": "direction must be 'long' or 'short'"}
        sl = params.get("sl_fraction")
        if sl is None:
            return {"error": "sl_fraction is required"}
        try:
            entry = ArmedEntry(
                direction=direction,
                timeframe=params.get("timeframe", "15m"),
                sl_fraction=float(sl),
                ttl_ticks=int(params.get("ttl_ticks", DEFAULT_TTL_TICKS)),
                created_tick=current_tick,
                note=params.get("note", ""),
            )
        except Exception as e:
            return {"error": f"invalid armed entry: {e}"}
        save_armed_entry(agent_dir, entry)
        return {"armed": entry.model_dump()}

    return {"error": f"unknown action '{action}' (use arm | disarm | status)"}


@mcp.tool()
async def manage_armed_entry(
    agent_id: str,
    action: str = "status",
    direction: str | None = None,
    sl_fraction: float | None = None,
    timeframe: str = "15m",
    ttl_ticks: int = 5,
    note: str = "",
) -> dict:
    """Arm a DETERMINISTIC entry that fires on the next confirmed Target Trend flip.

    Use this when the 15m lead-up shows a flip forming AND market/book confirm,
    so the entry executes the instant the confirmed flip prints — without waiting
    for the next tick to call manage_executors. If price reverses and no flip
    fires, the intent auto-cancels and nothing is entered.

    The engine fires it each tick: it creates the position_executor on a matching
    confirmed flip (TP +10% on margin, your sl_fraction as the stop, sized from
    config). It auto-cancels on an opposite flip, when a position opens, or after
    ttl_ticks. Firing honours execution_mode (simulated under dry_run).

    Args:
        agent_id: The trading agent instance ID (from [TICK INFO]).
        action: "arm" (set intent), "disarm" (clear it), or "status" (read it).
        direction: "long" or "short" — required for arm.
        sl_fraction: Stop-loss as a price fraction within [0.10/leverage, 0.20/leverage] — required for arm.
        timeframe: TT timeframe to watch (default "15m").
        ttl_ticks: Auto-expire after N ticks (default 5).
        note: Optional one-line rationale.

    Returns:
        {"armed": {...}} | {"disarmed": true} | {"armed": null}
    """
    return _local_manage_armed_entry({
        "agent_id": agent_id,
        "action": action,
        "direction": direction,
        "sl_fraction": sl_fraction,
        "timeframe": timeframe,
        "ttl_ticks": ttl_ticks,
        "note": note,
    })




@mcp.tool()
@handle_errors("manage trading agent")
async def manage_trading_agent(
    action: str,
    agent_id: str | None = None,
    strategy_id: str | None = None,
    name: str | None = None,
    description: str | None = None,
    instructions: str | None = None,
    agent_key: str | None = None,
    skills: list[str] | None = None,
    config: dict | None = None,
) -> dict:
    """Manage trading agents and strategies.

    Actions -- Strategies:
    - "list_strategies": List all strategies for the current user
    - "get_strategy": Get full strategy details including instructions (requires strategy_id)
    - "create_strategy": Create a new strategy (requires name, description, instructions)
    - "update_strategy": Update an existing strategy (requires strategy_id, plus fields to update)
    - "delete_strategy": Delete a strategy (requires strategy_id)

    Actions -- Lifecycle:
    - "list_agents": List all running agent instances with status
    - "start_agent": Start a new agent session (requires strategy_id, optional config overrides)
    - "stop_agent": Stop a running agent (requires agent_id)
    - "pause_agent": Pause a running agent (requires agent_id)
    - "resume_agent": Resume a paused agent (requires agent_id)

    Actions -- Routines (scoped to a strategy):
    - "list_routines": List global + agent-local routines for a strategy (requires strategy_id)
    - "run_routine": Execute a one-shot routine (requires strategy_id, name, optional config)

    Actions -- Journal:
    - "journal_read": Read journal entries (requires agent_id, optional section/max_entries)
    - "journal_write": Write a journal entry (requires agent_id, entry_type, text)

    Actions -- Monitoring:
    - "agent_tracker": Get the full tracker markdown (tick history, executor ledger, snapshots) (requires agent_id)
    - "agent_journal": Get recent journal entries and learnings (requires agent_id)

    Args:
        action: The action to perform.
        agent_id: Agent instance ID (for lifecycle/monitoring/journal actions).
        strategy_id: Strategy ID (for strategy/routine/start actions).
        name: Strategy name (for create/update) or routine name (for run_routine).
        description: Strategy description (for create/update).
        instructions: Strategy instructions text (for create/update).
        agent_key: Default LLM for the strategy (for create/update). Examples: "claude-code", "gemini", "copilot", "ollama:llama3.1", "ollama:qwen3:32b", "groq:llama-3.3-70b-versatile". Default "claude-code".
        skills: List of optional skill names to enable (for create/update).
        config: Agent config overrides (for create/update/start) or routine config (for run_routine).
            For start_agent, supports: agent_key (override strategy default), model_base_url (for LM Studio/vLLM),
            execution_mode, frequency_sec, total_amount_quote, trading_context, risk_limits, server_name, max_ticks.

    Returns:
        Action-specific result dict.
    """
    return await trading_agent.manage_trading_agent(
        action, agent_id, strategy_id, name, description,
        instructions, agent_key, skills, config,
    )


@mcp.tool()
@handle_errors("manage notes")
async def manage_notes(
    action: str,
    key: str | None = None,
    value: str | None = None,
) -> dict:
    """Manage persistent key-value notes for Condor's memory.

    Use this to remember facts across sessions: client chat IDs, server aliases,
    trading preferences, or any context the user asks you to remember.

    Actions:
    - "list": List all saved notes
    - "get": Get a specific note (requires key)
    - "set": Save a note (requires key and value)
    - "delete": Delete a note (requires key)

    Naming convention for keys:
    - Use dot-separated namespaces: "server.brigado_2.group_chat_id"
    - Common prefixes: "server.", "client.", "routine.", "trading."

    Args:
        action: The action to perform (list, get, set, delete)
        key: The note key (required for get, set, delete)
        value: The note value (required for set)

    Returns:
        Action-specific result dict.
    """
    return await notes.manage_notes(action, key, value)


# ---------------------------------------------------------------------------
# Backward-compatibility aliases for journal tools
# ---------------------------------------------------------------------------


@mcp.tool()
@handle_errors("journal read")
async def trading_agent_journal_read(
    agent_id: str,
    section: str = "recent",
    max_entries: int = 30,
) -> dict:
    """Read the trading agent's journal.

    Args:
        agent_id: The trading agent instance ID.
        section: What to read:
                 "recent" (last 10 decisions from run snapshots),
                 "learnings" (all learnings, max 20),
                 "summary" (current status one-liner),
                 "state" (alias for summary),
                 "full" (entire journal),
                 "runs" (list recent run snapshots),
                 "run:N" (read specific run snapshot, e.g. "run:3").
        max_entries: Max entries for recent/runs (default 30).

    Returns:
        {"content": "<journal text>"} or {"runs": [...]} for runs listing.
    """
    return trading_agent.journal_read(agent_id, section, max_entries)


@mcp.tool()
@handle_errors("journal write")
async def trading_agent_journal_write(
    agent_id: str,
    entry_type: str,
    text: str,
    reasoning: str = "",
    risk_note: str = "",
    tick: int = 0,
    category: str = "",
) -> dict:
    """Write to the trading agent's journal. Keep entries SHORT (one line).

    Args:
        agent_id: The trading agent instance ID.
        entry_type: "action", "learning", or "state".
            - "action": What you did this tick (auto-trimmed to last 10).
            - "learning": A new insight. Duplicates are auto-filtered. Only write
              if this is genuinely new and not already in learnings (max 20).
            - "state": Overwrite the current state snapshot (e.g. price, position, grids).
        text: The entry content. Keep it to ONE short line.
        reasoning: One-sentence reasoning (for actions only).
        risk_note: Optional risk note (for actions only).
        tick: Current tick number (for actions only).
        category: Learning category: "market" (observations, patterns, volatility)
            or "execution" (errors, fills, timing). Only used when entry_type="learning".
            Defaults to "market".

    Returns:
        {"written": true}
    """
    return trading_agent.journal_write(
        agent_id, entry_type, text, reasoning, risk_note, tick, category,
    )


if __name__ == "__main__":
    mcp.run()
