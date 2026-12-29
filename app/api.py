"""FastAPI backend and browser-based web chat for the CA Agent."""
from app.tracing import create_langfuse_callback, flush_langfuse

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

from app.graph import build_graph
from app.schemas import AgentResponse

load_dotenv()

app = FastAPI(
    title="CA Document Collection Agent",
    description="Web Chat interface for the CA Firm ITR/GST Agent.",
    version="1.0.0",
)

graph = build_graph()
langfuse_handler, langfuse_client = create_langfuse_callback()


def get_trace_config(thread_id: str):
    """Build graph configuration with optional Langfuse tracing."""

    config = {
        "configurable": {
            "thread_id": thread_id
        }
    }

    if langfuse_handler:
        config["callbacks"] = [langfuse_handler]

    return config

# ---------------------------------------------------------
# REQUEST MODELS
# ---------------------------------------------------------

class ChatIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=4000)


class ApproveIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    approve: bool


# ---------------------------------------------------------
# RESPONSE HELPERS
# ---------------------------------------------------------

def content_to_text(content) -> str:
    """Convert different LLM response formats into plain text."""

    if isinstance(content, str):
        return content

    if isinstance(content, list):
        text_parts = []

        for block in content:
            if isinstance(block, str):
                text_parts.append(block)

            elif isinstance(block, dict):
                text = block.get("text")

                if isinstance(text, str):
                    text_parts.append(text)

        return "\n".join(text_parts).strip() or (
            "The agent returned no readable text."
        )

    if content is None:
        return "The agent returned no response."

    return str(content)


def format_response(reply: str, pending_action=None):
    """Return a consistent structured response."""

    reply = content_to_text(reply)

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


# ---------------------------------------------------------
# WEB CHAT INTERFACE
# ---------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def web_chat():
    """Serve the browser-based chat interface."""

    return """
<!DOCTYPE html>
<html lang="en">

<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>CA Agent | Web Chat</title>

<style>

* {
    box-sizing: border-box;
}

body {
    margin: 0;
    font-family: Arial, sans-serif;
    background: #f4f7fb;
    color: #1f2937;
}

.container {
    max-width: 850px;
    height: 100vh;
    margin: auto;
    padding: 20px;
    display: flex;
    flex-direction: column;
}

header {
    background: white;
    padding: 18px 22px;
    border-radius: 12px;
    border: 1px solid #e5e7eb;
    margin-bottom: 15px;
}

header h2 {
    margin: 0 0 7px;
    font-size: 20px;
}

.status {
    font-size: 13px;
    color: #16834a;
}

#messages {
    flex: 1;
    overflow-y: auto;
    background: white;
    border: 1px solid #e5e7eb;
    border-radius: 12px;
    padding: 20px;
}

.message {
    max-width: 85%;
    padding: 12px 15px;
    border-radius: 12px;
    margin-bottom: 13px;
    line-height: 1.5;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
}

.user {
    background: #dbeafe;
    margin-left: auto;
}

.agent {
    background: #f1f5f9;
    margin-right: auto;
}

.approval {
    background: #fff7ed;
    border: 1px solid #fed7aa;
    padding: 15px;
    border-radius: 10px;
    margin-bottom: 15px;
}

.approval button {
    padding: 9px 15px;
    margin: 8px 8px 0 0;
    border: none;
    border-radius: 6px;
    cursor: pointer;
}

.approve {
    background: #15803d;
    color: white;
}

.reject {
    background: #dc2626;
    color: white;
}

.input-area {
    display: flex;
    gap: 10px;
    margin-top: 15px;
}

input {
    flex: 1;
    min-width: 0;
    padding: 14px;
    border: 1px solid #d1d5db;
    border-radius: 9px;
    font-size: 15px;
}

button.send {
    padding: 0 22px;
    border: none;
    border-radius: 9px;
    background: #087eaf;
    color: white;
    cursor: pointer;
}

button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
}

#notice {
    font-size: 13px;
    color: #64748b;
    margin-top: 8px;
}

@media(max-width: 600px) {

    .container {
        padding: 10px;
    }

    .message {
        max-width: 95%;
    }

    button.send {
        padding: 0 15px;
    }

}

</style>
</head>

<body>

<div class="container">

<header>
    <h2>CA Document Collection Agent</h2>
    <div class="status">● Agent API connected</div>
</header>

<div id="messages">

    <div class="message agent">
        Hello! I'm your CA Document Collection Assistant.

        I can help with ITR/GST documents, client records,
        payment status and follow-ups.

        How can I help you today?
    </div>

</div>

<div id="notice"></div>

<div class="input-area">

    <input
        id="messageInput"
        type="text"
        placeholder="Ask something..."
        maxlength="4000"
    >

    <button
        class="send"
        id="sendButton"
        onclick="sendMessage()"
    >
        Send
    </button>

</div>

</div>

<script>

const messages = document.getElementById("messages");
const input = document.getElementById("messageInput");
const sendButton = document.getElementById("sendButton");
const notice = document.getElementById("notice");


const threadId = sessionStorage.getItem("ca_agent_thread")
    || crypto.randomUUID();

sessionStorage.setItem("ca_agent_thread", threadId);


let waitingForApproval = false;


// ---------------------------------------------------------
// MESSAGE DISPLAY
// ---------------------------------------------------------

function addMessage(text, type) {

    const element = document.createElement("div");

    element.className = "message " + type;

    element.textContent = String(text ?? "");

    messages.appendChild(element);

    messages.scrollTop = messages.scrollHeight;

}


// ---------------------------------------------------------
// LOADING STATE
// ---------------------------------------------------------

function setBusy(busy) {

    sendButton.disabled = busy;

    input.disabled = busy;

}


// ---------------------------------------------------------
// SAFE API RESPONSE PARSING
// ---------------------------------------------------------

async function readResponse(response) {

    const rawText = await response.text();

    let result;

    try {

        result = JSON.parse(rawText);

    } catch {

        throw new Error(
            response.ok
                ? "The server returned an invalid response."
                : `Server error (${response.status}). Check the backend terminal.`
        );

    }

    if (!response.ok) {

        throw new Error(
            result.detail || `Request failed (${response.status})`
        );

    }

    return result;

}


// ---------------------------------------------------------
// SEND MESSAGE
// ---------------------------------------------------------

async function sendMessage() {

    const message = input.value.trim();

    if (!message || waitingForApproval) {
        return;
    }

    addMessage(message, "user");

    input.value = "";

    setBusy(true);

    notice.textContent = "Agent is thinking...";

    try {

        const response = await fetch("/chat", {

            method: "POST",

            headers: {
                "Content-Type": "application/json"
            },

            body: JSON.stringify({
                thread_id: threadId,
                message: message
            })

        });

        const result = await readResponse(response);

        addMessage(result.reply, "agent");

        if (
            result.requires_approval &&
            result.pending_action
        ) {

            showApproval(result.pending_action);

        }

    } catch (error) {

        addMessage(
            "Error: " + error.message,
            "agent"
        );

    } finally {

        setBusy(waitingForApproval);

        notice.textContent = "";

        if (!waitingForApproval) {
            input.focus();
        }

    }

}


// ---------------------------------------------------------
// APPROVAL INTERFACE
// ---------------------------------------------------------

function showApproval(action) {

    waitingForApproval = true;

    setBusy(true);

    const box = document.createElement("div");

    box.className = "approval";


    const heading = document.createElement("strong");

    heading.textContent = "Human approval required";


    const details = document.createElement("pre");

    details.style.whiteSpace = "pre-wrap";

    details.textContent = JSON.stringify(
        action,
        null,
        2
    );


    const approveButton = document.createElement("button");

    approveButton.className = "approve";

    approveButton.textContent = "Approve";


    const rejectButton = document.createElement("button");

    rejectButton.className = "reject";

    rejectButton.textContent = "Reject";


    approveButton.onclick = () => {
        decideApproval(true, box);
    };

    rejectButton.onclick = () => {
        decideApproval(false, box);
    };


    box.append(
        heading,
        details,
        document.createElement("br"),
        approveButton,
        rejectButton
    );


    messages.appendChild(box);

    messages.scrollTop = messages.scrollHeight;

}


// ---------------------------------------------------------
// APPROVE OR REJECT ACTION
// ---------------------------------------------------------

async function decideApproval(approve, box) {

    const buttons = box.querySelectorAll("button");

    buttons.forEach(button => {
        button.disabled = true;
    });

    notice.textContent = "Processing approval...";

    try {

        const response = await fetch("/approve", {

            method: "POST",

            headers: {
                "Content-Type": "application/json"
            },

            body: JSON.stringify({
                thread_id: threadId,
                approve: approve
            })

        });

        const result = await readResponse(response);


        addMessage(
            approve
                ? "Action approved."
                : "Action rejected.",
            "user"
        );


        if (result.reply) {

            addMessage(
                result.reply,
                "agent"
            );

        }


        if (
            result.requires_approval &&
            result.pending_action
        ) {

            box.remove();

            showApproval(result.pending_action);

            return;

        }


        box.remove();

        waitingForApproval = false;

        setBusy(false);

        input.focus();


    } catch (error) {

        addMessage(
            "Approval error: " + error.message,
            "agent"
        );

        buttons.forEach(button => {
            button.disabled = false;
        });

    } finally {

        notice.textContent = "";

    }

}


// ---------------------------------------------------------
// ENTER KEY SUPPORT
// ---------------------------------------------------------

input.addEventListener("keydown", event => {

    if (event.key === "Enter") {

        sendMessage();

    }

});

</script>

</body>
</html>
"""


# ---------------------------------------------------------
# HEALTH CHECK
# ---------------------------------------------------------

@app.get("/health")
def health():
    return {"ok": True}


# ---------------------------------------------------------
# CHAT ENDPOINT
# ---------------------------------------------------------

@app.post("/chat")
def chat(body: ChatIn):

    config = get_trace_config(body.thread_id)

    out = graph.invoke(
        {
            "messages": [
                HumanMessage(content=body.message)
            ]
        },
        config,
    )
    flush_langfuse(langfuse_client)

    reply = content_to_text(
        out["messages"][-1].content
    )

    return format_response(
        reply,
        out.get("pending_action"),
    )


# ---------------------------------------------------------
# HUMAN APPROVAL ENDPOINT
# ---------------------------------------------------------
@app.post("/approve")
def approve(body: ApproveIn):
    config = get_trace_config(body.thread_id)

    if not body.approve:
        state = graph.get_state(config)
        pending_action = state.values.get("pending_action")

        if pending_action:
            from langchain_core.messages import ToolMessage

            graph.update_state(
                config,
                {
                    "messages": [
                        ToolMessage(
                            content="Action rejected by human approval.",
                            tool_call_id=pending_action["id"],
                        )
                    ],
                    "pending_action": None,
                    "approved": False,
                },
            )

        return format_response(
            "Action rejected. Nothing was executed."
        )

    graph.update_state(
        config,
        {"approved": True},
        as_node="agent",
    )

    out = graph.invoke(None, config)
    flush_langfuse(langfuse_client)

    reply = content_to_text(
        out["messages"][-1].content
    )

    return format_response(
        reply,
        out.get("pending_action"),
    )
