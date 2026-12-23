"""Registered tools for the CA Firm ITR/GST Document Collection Agent."""

from app.tools.example_tool import (
    lookup_client,
    search_records,
    send_message,
    get_payment_status,
    get_calendar_events,
    lookup_document,
    check_missing_documents,
)

from app.tools.knowledge import search_knowledge_base


# Tools available to the agent
TOOLS = [
    lookup_client,
    search_records,
    send_message,
    get_payment_status,
    get_calendar_events,
    lookup_document,
    check_missing_documents,
    search_knowledge_base,
]


# Tools requiring human approval
NEEDS_APPROVAL = {
    "send_message",
}