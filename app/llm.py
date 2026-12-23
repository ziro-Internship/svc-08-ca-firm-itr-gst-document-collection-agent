"""Language model configuration and offline tool-calling support."""

import os
import re
import uuid

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)


class OfflineLLM:
    """Rule-based LLM for testing tool-calling without an API key."""

    def bind_tools(self, tools):
        self.available_tools = {tool.name for tool in tools}
        return self

    def invoke(self, messages: list[BaseMessage]) -> AIMessage:
        last = messages[-1]

        # Handle tool results
        if isinstance(last, ToolMessage):
            return AIMessage(
                content=f"Here is what I found: {last.content}"
            )

        text = last.content if isinstance(last, HumanMessage) else ""
        text = str(text).strip()

        # Internal knowledge-base retrieval
        if re.search(
            r"\b(itr|gst|tax|sop|verification|document requirements|"
            r"filing requirements|collection procedure)\b",
            text,
            re.I,
        ):
            return _call(
                "search_knowledge_base",
                {"query": text},
            )

        # Client and record search
        if re.search(r"\b(find|search|look up)\b", text, re.I):
            query = re.sub(
                r"^(find|search|look up)\s+",
                "",
                text,
                flags=re.I,
            ).strip(" .?!")

            return _call(
                "search_records",
                {"query": query, "firm_id": "F001"},
            )

        # Payment status
        if re.search(r"\b(payment|payments)\b", text, re.I):
            client_id = _extract_client_id(text)

            if client_id:
                return _call(
                    "get_payment_status",
                    {"client_id": client_id, "firm_id": "F001"},
                )

        # Missing documents
        if re.search(r"\bmissing documents?\b", text, re.I):
            client_id = _extract_client_id(text)

            if client_id:
                return _call(
                    "check_missing_documents",
                    {"client_id": client_id, "firm_id": "F001"},
                )

        # Document lookup
        if re.search(r"\b(documents?|files?)\b", text, re.I):
            client_id = _extract_client_id(text)

            if client_id:
                return _call(
                    "lookup_document",
                    {"client_id": client_id, "firm_id": "F001"},
                )

        # Calendar and follow-ups
        if re.search(r"\b(calendar|follow.?ups?|schedule)\b", text, re.I):
            return _call(
                "get_calendar_events",
                {"firm_id": "F001"},
            )

        # Client messaging
        sent = re.search(
            r"(?:send|message)\s+(\w+)\s*[:,-]\s*(.+)",
            text,
            re.I,
        )

        if sent:
            return _call(
                "send_message",
                {
                    "to": sent.group(1),
                    "text": sent.group(2).strip(),
                },
            )

        # General response
        return AIMessage(
            content=(
                "I can help with client searches, documents, "
                "payments, calendar follow-ups, knowledge-base "
                "questions and messaging."
            )
        )


def _extract_client_id(text: str) -> str:
    match = re.search(r"\bC\d+\b", text, re.I)
    return match.group(0).upper() if match else ""


def _call(name: str, args: dict) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": name,
                "args": args,
                "id": f"call_{uuid.uuid4().hex[:8]}",
            }
        ],
    )


def get_llm():
    model = os.getenv("LLM_MODEL", "").strip()

    if not model:
        return OfflineLLM()

    from langchain.chat_models import init_chat_model

    return init_chat_model(model, temperature=0)