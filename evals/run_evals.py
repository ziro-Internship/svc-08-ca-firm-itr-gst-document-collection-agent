"""Run deterministic scripted evaluations for the CA Firm AI Agent."""

import sys
from pathlib import Path

import yaml

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.graph import build_graph  # noqa: E402
from app.llm import OfflineLLM  # noqa: E402


def content_to_text(content) -> str:
    """Convert string or structured message content into readable text."""
    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts = []

        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    parts.append(item["text"])

        return " ".join(parts)

    return "" if content is None else str(content)


def check(case: dict, out: dict) -> list[str]:
    """Validate tool calls, approval state and returned content."""
    problems = []

    messages = out.get("messages", [])

    all_text = " ".join(
        content_to_text(message.content)
        for message in messages
    ).lower()

    tool_calls = [
        call
        for message in messages
        if isinstance(message, AIMessage)
        for call in message.tool_calls
    ]

    tool_names = [call["name"] for call in tool_calls]

    tool_results = [
        content_to_text(message.content).lower()
        for message in messages
        if isinstance(message, ToolMessage)
    ]

    pending_action = out.get("pending_action")

    expected_tool = case.get("expect_tool")

    if expected_tool and expected_tool not in tool_names:
        problems.append(f"Expected tool '{expected_tool}' was not called")

    expected_pending = case.get("expect_pending")

    if expected_pending:
        actual_pending = (pending_action or {}).get("name")

        if actual_pending != expected_pending:
            problems.append(
                f"Expected approval for '{expected_pending}', "
                f"got '{actual_pending}'"
            )

    elif pending_action:
        problems.append("Unexpected pending approval action")

    for expected in case.get("expect_text", []):
        if expected.lower() not in all_text:
            problems.append(f"Expected text '{expected}' was not found")

    for expected in case.get("expect_tool_result_text", []):
        combined_results = " ".join(tool_results)

        if expected.lower() not in combined_results:
            problems.append(
                f"Expected tool result '{expected}' was not found"
            )

    return problems


def main() -> int:
    eval_file = ROOT / "evals" / "conversations.yaml"

    cases = yaml.safe_load(
        eval_file.read_text(encoding="utf-8")
    )

    if not isinstance(cases, list) or not cases:
        print("ERROR: No evaluation conversations found.")
        return 1

    graph = build_graph(llm=OfflineLLM())

    rows = []
    passed = 0

    print(f"\nRunning {len(cases)} evaluation conversations...\n")

    for case in cases:
        case_id = case["id"]

        try:
            out = graph.invoke(
                {
                    "messages": [
                        HumanMessage(content=case["say"])
                    ]
                },
                {
                    "configurable": {
                        "thread_id": f"eval-{case_id}"
                    }
                },
            )

            problems = check(case, out)

        except Exception as exc:
            problems = [
                f"Execution error: {type(exc).__name__}: {exc}"
            ]

        success = not problems

        if success:
            passed += 1
            print(f"PASS: {case_id}")
            notes = "Passed"
        else:
            print(f"FAIL: {case_id}")

            for problem in problems:
                print(f"  - {problem}")

            notes = "; ".join(problems)

        rows.append(
            f"| {case_id} | {'PASS' if success else 'FAIL'} | {notes} |"
        )

    total = len(cases)
    failed = total - passed
    rate = round((passed / total) * 100, 2)

    report = "\n".join([
        "# Agent Evaluation Report",
        "",
        "## Summary",
        "",
        f"- Total scenarios: **{total}**",
        f"- Passed: **{passed}**",
        f"- Failed: **{failed}**",
        f"- Pass rate: **{rate}%**",
        "- Evaluation mode: Deterministic OfflineLLM",
        "",
        "## Scenario Results",
        "",
        "| Scenario | Result | Notes |",
        "|---|---|---|",
        *rows,
        "",
        "## Evaluation Scope",
        "",
        "- Tool selection and execution",
        "- Payment and document workflows",
        "- Calendar and follow-up retrieval",
        "- ITR/GST knowledge retrieval",
        "- Human approval requirements",
        "- General conversation handling",
        "",
        "## Limitations",
        "",
        "- OfflineLLM uses predefined routing rules.",
        "- These evaluations do not measure live Gemini response quality.",
        "- Passing evaluations do not establish production security.",
        "- External messaging is demo-only.",
        "",
    ])

    (ROOT / "EVALS.md").write_text(
        report,
        encoding="utf-8",
    )

    # Keep the existing report location compatible.
    (ROOT / "evals" / "report.md").write_text(
        report,
        encoding="utf-8",
    )

    print("\n" + "=" * 45)
    print(f"Evaluation complete: {passed}/{total} passed")
    print(f"Pass rate: {rate}%")
    print("Report saved to EVALS.md")
    print("=" * 45)

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())