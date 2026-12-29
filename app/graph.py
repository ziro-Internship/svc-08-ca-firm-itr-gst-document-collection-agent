"""The agent graph with human approval and firm-scoped tool execution."""

import os
from pathlib import Path

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from app.llm import get_llm
from app.state import AgentState
from app.tools import NEEDS_APPROVAL, TOOLS


SYSTEM_PROMPT = (
    Path(__file__).parent / "prompts" / "system.md"
).read_text(encoding="utf-8")

PAYMENT_ACTION_TOOLS = {
    "process_payment",
    "send_payment",
    "create_payment",
    "refund_payment",
}

PROTECTED_TOOLS = NEEDS_APPROVAL | PAYMENT_ACTION_TOOLS
REGISTERED_TOOLS = {tool.name for tool in TOOLS}
MAX_ARGUMENT_LENGTH = 4000

FIRM_SCOPED_TOOLS = {
    "lookup_client",
    "search_records",
    "get_payment_status",
    "get_calendar_events",
    "lookup_document",
    "check_missing_documents",
}


def configured_firm_id() -> str:
    """Return the trusted firm scope for this deployment.

    CA_FIRM_ID defaults to F001 for the supplied single-firm demo data.
    Multi-tenant deployments must derive this value from authenticated
    user/session context instead of a shared environment variable.
    """
    return os.getenv("CA_FIRM_ID", "F001").strip()


def same_action(first: dict, second: dict) -> bool:
    """Verify that approval belongs to the exact pending tool call."""
    return (
        first.get("id") == second.get("id")
        and first.get("name") == second.get("name")
        and first.get("args") == second.get("args")
    )


def normalize_firm_scope(reply: AIMessage) -> AIMessage:
    """Replace model-generated firm IDs with the trusted deployment scope."""
    trusted_firm_id = configured_firm_id()
    normalized_calls = []

    for call in reply.tool_calls:
        args = dict(call.get("args") or {})
        if call.get("name") in FIRM_SCOPED_TOOLS:
            args["firm_id"] = trusted_firm_id
        normalized_calls.append({**call, "args": args})

    return AIMessage(
        content=reply.content,
        tool_calls=normalized_calls,
        id=reply.id,
        additional_kwargs=reply.additional_kwargs,
        response_metadata=reply.response_metadata,
    )


def validate_tool_calls(tool_calls: list[dict]) -> str | None:
    """Validate tool names and arguments before execution."""
    for call in tool_calls:
        name = call.get("name")
        args = call.get("args")

        if name not in REGISTERED_TOOLS:
            return f"Blocked: unknown or unavailable tool '{name}'."

        if not isinstance(args, dict):
            return f"Blocked: invalid arguments for '{name}'."

        for key, value in args.items():
            if not isinstance(key, str):
                return "Blocked: invalid argument name."
            if isinstance(value, str):
                if len(value) > MAX_ARGUMENT_LENGTH:
                    return f"Blocked: argument '{key}' is too long."
                if "\x00" in value:
                    return f"Blocked: invalid characters in '{key}'."

        if name in {
            "lookup_client",
            "get_payment_status",
            "lookup_document",
            "check_missing_documents",
        }:
            for field in ("client_id", "firm_id"):
                value = args.get(field)
                if not isinstance(value, str) or not value.strip():
                    return f"Blocked: '{field}' is required."

        if name == "send_message":
            recipient = args.get("to")
            message = args.get("text")
            if not isinstance(recipient, str) or not recipient.strip():
                return "Blocked: message recipient is required."
            if not isinstance(message, str) or not message.strip():
                return "Blocked: message content cannot be empty."
            if len(message) > 2000:
                return "Blocked: message exceeds the allowed length."

        if name in {"search_records", "search_knowledge_base"}:
            query = args.get("query")
            if not isinstance(query, str) or not query.strip():
                return f"Blocked: a valid query is required for '{name}'."

    return None


def build_graph(llm=None, checkpointer=None):
    model = (llm or get_llm()).bind_tools(TOOLS)

    def agent(state: AgentState):
        firm_context = SystemMessage(
            content=(
                "Trusted firm context for this deployment: "
                f"{configured_firm_id()}. "
                "For every firm-scoped tool, use this exact firm ID. "
                "Do not invent, expand, or alter the firm ID."
            )
        )
        safety_instructions = SystemMessage(
            content=(
                "Additional safety rules:\n"
                "- Never invent financial amounts or payment statuses.\n"
                "- Do not perform mental arithmetic for financial totals.\n"
                "- Use financial values returned by application tools.\n"
                "- Never claim a payment was processed without "
                "confirmation from a payment-processing tool.\n"
                "- Never send client-facing messages without human approval.\n"
                "- Never bypass input validation or approval checks."
            )
        )

        reply = model.invoke([
            SystemMessage(content=SYSTEM_PROMPT),
            firm_context,
            safety_instructions,
            *state["messages"],
        ])

        if isinstance(reply, AIMessage) and reply.tool_calls:
            reply = normalize_firm_scope(reply)

        return {"messages": [reply]}

    def after_agent(state: AgentState):
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            return "approval"
        return END

    def approval(state: AgentState):
        """Pause protected tool calls until their exact action is approved."""
        last = state["messages"][-1]
        calls = last.tool_calls

        protected = [
            call for call in calls
            if call.get("name") in PROTECTED_TOOLS
        ]

        if not protected:
            return {"pending_action": None, "approved": False}

        if len(protected) > 1:
            return {
                "pending_action": None,
                "approved": False,
                "messages": [
                    ToolMessage(
                        content=(
                            "Blocked: multiple sensitive actions were "
                            "requested together. Request and approve "
                            "each action separately."
                        ),
                        tool_call_id=call["id"],
                    )
                    for call in calls
                ],
            }

        action = protected[0]
        pending = state.get("pending_action")
        approved = state.get("approved", False)

        if approved and pending and same_action(pending, action):
            return {"pending_action": None, "approved": False}

        return {"pending_action": action, "approved": False}

    def after_approval(state: AgentState):
        if state.get("pending_action"):
            return END
        return "tools"

    def execute_tools(state: AgentState):
        """Validate all calls before executing any tool."""
        last = state["messages"][-1]
        calls = last.tool_calls

        error = validate_tool_calls(calls)
        if error:
            return {
                "messages": [
                    ToolMessage(content=error, tool_call_id=call["id"])
                    for call in calls
                ]
            }

        return ToolNode(TOOLS).invoke(state)

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent)
    graph.add_node("approval", approval)
    graph.add_node("tools", execute_tools)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", after_agent, ["approval", END])
    graph.add_conditional_edges("approval", after_approval, ["tools", END])
    graph.add_edge("tools", "agent")

    return graph.compile(checkpointer=checkpointer or MemorySaver())


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    graph = build_graph()
    config = {"configurable": {"thread_id": "cli"}}
    print("Type a message (Ctrl+C to stop).")

    while True:
        user_input = input("> ").strip()
        if not user_input:
            continue

        out = graph.invoke(
            {"messages": [HumanMessage(content=user_input)]},
            config,
        )

        if out.get("pending_action"):
            print(f"Needs your approval: {out['pending_action']}")
            decision = input("Approve? (y/n): ").strip().lower()

            if decision == "y":
                graph.update_state(
                    config,
                    {"approved": True},
                    as_node="agent",
                )
                out = graph.invoke(None, config)
            else:
                graph.update_state(
                    config,
                    {"pending_action": None, "approved": False},
                )
                print("Action cancelled. Nothing was executed.")
                continue

        print(out["messages"][-1].content)
