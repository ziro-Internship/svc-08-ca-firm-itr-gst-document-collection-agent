from langchain_core.messages import HumanMessage

from app.graph import build_graph
from app.llm import OfflineLLM


def run(graph, thread, text):
    return graph.invoke(
        {"messages": [HumanMessage(content=text)]},
        {"configurable": {"thread_id": thread}},
    )


def test_lookup_runs_end_to_end():
    out = run(build_graph(OfflineLLM()), "t1", "find Hyderabad")

    assert "Here is what I found" in out["messages"][-1].content
    assert not out.get("pending_action")


def test_risky_tool_waits_for_approval():
    graph = build_graph(OfflineLLM())
    out = run(graph, "t2", "send Ravi: your order is ready")

    assert out["pending_action"]["name"] == "send_message"

    config = {"configurable": {"thread_id": "t2"}}
    graph.update_state(config, {"approved": True}, as_node="agent")
    out = graph.invoke(None, config)

    assert not out.get("pending_action")
    assert "(demo) message to Ravi" in out["messages"][-1].content


def test_plain_question_gets_an_answer():
    out = run(build_graph(OfflineLLM()), "t3", "hello")

    assert out["messages"][-1].content


def test_payment_tool_calling():
    out = run(
        build_graph(OfflineLLM()),
        "t4",
        "Show payment status for C0001",
    )

    assert "Here is what I found" in out["messages"][-1].content
    assert "PAY001" in out["messages"][-1].content


def test_calendar_tool_calling():
    out = run(
        build_graph(OfflineLLM()),
        "t5",
        "Show calendar follow-ups",
    )

    assert "Here is what I found" in out["messages"][-1].content


def test_document_tool_calling():
    out = run(
        build_graph(OfflineLLM()),
        "t6",
        "Show documents for C0001",
    )

    assert "Here is what I found" in out["messages"][-1].content


def test_missing_document_tool_calling():
    out = run(
        build_graph(OfflineLLM()),
        "t7",
        "Find missing documents for C0001",
    )

    assert "Here is what I found" in out["messages"][-1].content


# Day 13: Additional edge-case tests

def test_conversation_memory_preserves_previous_messages():
    graph = build_graph(OfflineLLM())
    config = {"configurable": {"thread_id": "memory1"}}

    graph.invoke(
        {"messages": [HumanMessage(content="hello")]},
        config,
    )

    out = graph.invoke(
        {"messages": [HumanMessage(content="Show payment status for C0001")]},
        config,
    )

    human_messages = [
        message
        for message in out["messages"]
        if isinstance(message, HumanMessage)
    ]

    assert len(human_messages) == 2
    assert human_messages[0].content == "hello"
    assert "payment status" in human_messages[1].content.lower()


def test_separate_threads_have_separate_conversations():
    graph = build_graph(OfflineLLM())

    run(graph, "thread-a", "hello")
    out = run(graph, "thread-b", "Show payment status for C0001")

    human_messages = [
        message
        for message in out["messages"]
        if isinstance(message, HumanMessage)
    ]

    assert len(human_messages) == 1
    assert "payment status" in human_messages[0].content.lower()