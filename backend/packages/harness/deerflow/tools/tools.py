import logging

from langchain.tools import tool
from langchain_core.tools import BaseTool

from deerflow.config import get_app_config
from deerflow.config.app_config import AppConfig
from deerflow.config.registry_overlay import registry_tools
from deerflow.reflection import resolve_variable
from deerflow.sandbox.security import is_host_bash_allowed
from deerflow.tools.builtins import ask_clarification_tool, present_file_tool, task_tool, view_image_tool
from deerflow.tools.builtins.tool_search import reset_deferred_registry

logger = logging.getLogger(__name__)

BUILTIN_TOOLS = [
    present_file_tool,
    ask_clarification_tool,
]

SUBAGENT_TOOLS = [
    task_tool,
    # task_status_tool is no longer exposed to LLM (backend handles polling internally)
]


def _is_host_bash_tool(tool: object) -> bool:
    """Return True if the tool config represents a host-bash execution surface."""
    group = getattr(tool, "group", None)
    use = getattr(tool, "use", None)
    if group == "bash":
        return True
    if use == "deerflow.sandbox.tools:bash_tool":
        return True
    return False


def get_available_tools(
    groups: list[str] | None = None,
    include_mcp: bool = True,
    model_name: str | None = None,
    subagent_enabled: bool = False,
    *,
    app_config: AppConfig | None = None,
) -> list[BaseTool]:
    """Get all available tools from config.

    Note: MCP tools should be initialized at application startup using
    `initialize_mcp_tools()` from deerflow.mcp module.

    Args:
        groups: Optional list of tool groups to filter by.
        include_mcp: Whether to include tools from MCP servers (default: True).
        model_name: Optional model name to determine if vision tools should be included.
        subagent_enabled: Whether to include subagent tools (task, task_status).

    Returns:
        List of available tools.
    """
    config = app_config or get_app_config()
    tool_configs = [tool for tool in config.tools if groups is None or tool.group in groups]
    # model-config：运行时名册取自库时，搜索 / 抓取与识别工具由名册里的绑定提供（app 侧注入，见
    # ``registry_overlay.registry_tools``）。挂上来的工具按名字顶掉所有同名的工具——``tools`` 段里的在加载前
    # 让位，内置 / MCP / ACP 的在去重时让位；没注入（CLI / 回滚 / 名册 degraded）时是空，``tools`` 段原样加载
    mounted = registry_tools(groups)
    taken = {tool.name for tool in mounted}
    if taken:
        yielded = sorted({tool.name for tool in tool_configs if tool.name in taken})
        if yielded:
            logger.info("model-config: tools 段里的 %s 由运行时名册里的绑定接管，不再从配置加载", "、".join(yielded))
        tool_configs = [tool for tool in tool_configs if tool.name not in taken]

    # Do not expose host bash by default when LocalSandboxProvider is active.
    if not is_host_bash_allowed(config):
        tool_configs = [tool for tool in tool_configs if not _is_host_bash_tool(tool)]

    loaded_tools_raw = [(cfg, resolve_variable(cfg.use, BaseTool)) for cfg in tool_configs]

    # Warn when the config ``name`` field and the tool object's ``.name``
    # attribute diverge — this mismatch is the root cause of issue #1803 where
    # the LLM receives one name in its tool schema but the runtime router
    # recognises a different name, producing "not a valid tool" errors.
    for cfg, loaded in loaded_tools_raw:
        if cfg.name != loaded.name:
            logger.warning(
                "Tool name mismatch: config name %r does not match tool .name %r (use: %s). The tool's own .name will be used for binding.",
                cfg.name,
                loaded.name,
                cfg.use,
            )

    loaded_tools = [t for _, t in loaded_tools_raw]

    # Conditionally add tools based on config
    builtin_tools = BUILTIN_TOOLS.copy()
    skill_evolution_config = getattr(config, "skill_evolution", None)
    if getattr(skill_evolution_config, "enabled", False):
        from deerflow.tools.skill_manage_tool import skill_manage_tool

        builtin_tools.append(skill_manage_tool)

    # Add subagent tools only if enabled via runtime parameter
    if subagent_enabled:
        builtin_tools.extend(SUBAGENT_TOOLS)
        logger.info("Including subagent tools (task)")

    # If no model_name specified, use the first model (default)
    if model_name is None and config.models:
        model_name = config.models[0].name

    # Add view_image_tool only if the model supports vision
    model_config = config.get_model_config(model_name) if model_name else None
    if model_config is not None and model_config.supports_vision:
        builtin_tools.append(view_image_tool)
        logger.info(f"Including view_image_tool for model '{model_name}' (supports_vision=True)")

    # Get cached MCP tools if enabled
    # NOTE: We use ExtensionsConfig.from_file() instead of config.extensions
    # to always read the latest configuration from disk. This ensures that changes
    # made through the Gateway API (which runs in a separate process) are immediately
    # reflected when loading MCP tools.
    mcp_tools = []
    # Reset deferred registry upfront to prevent stale state from previous calls
    reset_deferred_registry()
    if include_mcp:
        try:
            from deerflow.config.extensions_config import ExtensionsConfig
            from deerflow.mcp.cache import get_cached_mcp_tools

            extensions_config = ExtensionsConfig.from_file()
            if extensions_config.get_enabled_mcp_servers():
                mcp_tools = get_cached_mcp_tools()
                if mcp_tools:
                    logger.info(f"Using {len(mcp_tools)} cached MCP tool(s)")

                    # When tool_search is enabled, register MCP tools in the
                    # deferred registry and add tool_search to builtin tools.
                    if config.tool_search.enabled:
                        from deerflow.tools.builtins.tool_search import DeferredToolRegistry, set_deferred_registry
                        from deerflow.tools.builtins.tool_search import tool_search as tool_search_tool

                        registry = DeferredToolRegistry()
                        for t in mcp_tools:
                            registry.register(t)
                        set_deferred_registry(registry)
                        builtin_tools.append(tool_search_tool)
                        logger.info(f"Tool search active: {len(mcp_tools)} tools deferred")
        except ImportError:
            logger.warning("MCP module not available. Install 'langchain-mcp-adapters' package to enable MCP tools.")
        except Exception as e:
            logger.error(f"Failed to get cached MCP tools: {e}")

    # Add invoke_acp_agent tool if any ACP agents are configured
    acp_tools: list[BaseTool] = []
    try:
        from deerflow.config.acp_config import get_acp_agents
        from deerflow.tools.builtins.invoke_acp_agent_tool import build_invoke_acp_agent_tool

        acp_agents = get_acp_agents()
        if acp_agents:
            acp_tools.append(build_invoke_acp_agent_tool(acp_agents))
            logger.info(f"Including invoke_acp_agent tool ({len(acp_agents)} agent(s): {list(acp_agents.keys())})")
    except Exception as e:
        logger.warning(f"Failed to load ACP tool: {e}")

    logger.info(f"Total tools loaded: {len(loaded_tools)}, built-in tools: {len(builtin_tools)}, MCP tools: {len(mcp_tools)}, ACP tools: {len(acp_tools)}")

    # Deduplicate by tool name — config-loaded tools take priority, followed by
    # built-ins, MCP tools, and ACP tools.  Duplicate names cause the LLM to
    # receive ambiguous or concatenated function schemas (issue #1803).
    all_tools = mounted + loaded_tools + builtin_tools + mcp_tools + acp_tools
    # 名册挂上来的工具排在最前、按名字接管同名的内置 / MCP / ACP 工具：有意接管，不算「重复注册」
    seen_names: set[str] = set(taken)
    unique_tools: list[BaseTool] = list(mounted)
    for t in all_tools[len(mounted) :]:
        if t.name not in seen_names:
            unique_tools.append(t)
            seen_names.add(t.name)
        elif t.name not in taken:
            logger.warning(
                "Duplicate tool name %r detected and skipped — check your config.yaml and MCP server registrations (issue #1803).",
                t.name,
            )

    # C-06 (2026-08-13, decision D2): an agent that declares the web group but
    # ends up with zero web tools must not silently work without search — log a
    # startup warning and bind a single "search unavailable" tool so the agent
    # gets an explicit reason in the tool result instead of hallucinating or
    # failing on a missing tool. No fallback search backend is introduced
    # (DDG/jina are GFW-blocked; so_360 remains a deliberate future option).
    if groups and "web" in groups:
        # 名册挂上来的 web 组工具也算数：它供上了搜索 / 抓取，就不该再绑「搜索不可用」
        config_web_tools = sum(1 for cfg in tool_configs if cfg.group == "web") + sum(1 for tool in mounted if (tool.metadata or {}).get("group") == "web")
        if config_web_tools == 0 and not mcp_tools:
            try:
                from deerflow.mcp.cache import get_last_mcp_load_error

                mcp_error = get_last_mcp_load_error()
            except Exception:
                mcp_error = None
            reason = mcp_error or "config.yaml 未配置 web 组工具（config.example.yaml 有 web_search/web_fetch/image_search 三条）"
            logger.warning("Agent requested tool group 'web' but 0 web tools are available: %s", reason)
            unique_tools.append(_build_search_unavailable_tool(reason))

    return unique_tools


def _build_search_unavailable_tool(reason: str) -> BaseTool:
    """A single fallback tool that reports search unavailability to the agent."""

    @tool("web_search_unavailable")
    def web_search_unavailable() -> str:
        """Use ONLY when you would otherwise need web search.

        Web search is currently unavailable in this environment; call this to
        learn the reason instead of guessing or failing.
        """
        return f"搜索服务不可用：{reason}。请明确告知用户搜索功能当前不可用，并尝试用已有材料完成任务。"

    return web_search_unavailable
