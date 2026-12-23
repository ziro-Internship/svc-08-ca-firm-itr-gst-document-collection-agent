"""HTTP API for your agent (Day 12). Run: uvicorn app.api:app --reload"""
"""HTTP API for the CA Document Collection Agent."""

from dotenv import load_dotenv
from fastapi import FastAPI
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

from app.graph import build_graph
from app.schemas import AgentResponse

load_dotenv()

app = FastAPI(title="Agent API")
graph = build_graph()


class ChatIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=4000)


class ApproveIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    approve: bool


def format_response(reply: str, pending_action=None):
    """Return a consistent structured response."""

    response = AgentResponse(
        status="pending" if pending_action else "success",
        message=reply,
        data=pending_action,
        requires_approval=pending_action is not None,
    )

    return {
        **response.model_dump(),
        "reply": reply,
        "pending_action": pending_action,
    }


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/chat")
def chat(body: ChatIn):
    out = graph.invoke(
        {"messages": [HumanMessage(content=body.message)]},
        {"configurable": {"thread_id": body.thread_id}},
    )

    reply = out["messages"][-1].content

    return format_response(reply, out.get("pending_action"))


@app.post("/approve")
def approve(body: ApproveIn):
    config = {"configurable": {"thread_id": body.thread_id}}

    if not body.approve:
        graph.update_state(config, {"pending_action": None})

        return format_response("Okay, I won't do that.")

    graph.update_state(
        config,
        {"approved": True},
        as_node="agent",
    )

    out = graph.invoke(None, config)
    reply = out["messages"][-1].content

    return format_response(reply, out.get("pending_action"))