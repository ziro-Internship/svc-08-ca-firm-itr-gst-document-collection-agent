"""Registered tools for the CA Firm ITR/GST Document Collection Agent."""

from app.tools.example_tool import (
    lookup_client,
    search_records,
    send_message,
)

# Tools available to the agent
TOOLS = [
    lookup_client,
    search_records,
    send_message,
]

# Tools requiring human approval
NEEDS_APPROVAL = {
    "send_message",
}