"""FastAPI backend and responsive browser-based chat for the CA Agent."""

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from langchain_core.messages import HumanMessage, ToolMessage
from pydantic import BaseModel, Field

from app.graph import build_graph
from app.schemas import AgentResponse
from app.tracing import create_langfuse_callback, flush_langfuse

# =============================================================================
# APPLICATION SETUP
# =============================================================================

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
    config = {"configurable": {"thread_id": thread_id}}

    if langfuse_handler:
        config["callbacks"] = [langfuse_handler]

    return config


# =============================================================================
# REQUEST MODELS
# =============================================================================

class ChatIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=4000)


class ApproveIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    approve: bool


# =============================================================================
# RESPONSE HELPERS
# =============================================================================

def content_to_text(content) -> str:
    """Convert supported LLM response formats into plain text."""
    if isinstance(content, str):
        return content.strip()

    if isinstance(content, list):
        text_parts = []

        for block in content:
            if isinstance(block, str):
                text_parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    text_parts.append(text)

        return "\n".join(text_parts).strip()

    if content is None:
        return ""

    return str(content).strip()


def format_response(reply: str, pending_action=None):
    """Return a consistent structured response."""
    reply = content_to_text(reply)

    if pending_action and not reply:
        reply = (
            "This action is ready for review. "
            "Please approve or reject it before it proceeds."
        )
    elif not reply:
        reply = "I couldn't generate a response. Please try asking again."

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


# =============================================================================
# WEB CHAT INTERFACE
# =============================================================================

@app.get("/", response_class=HTMLResponse)
def web_chat():
    """Serve the responsive CA Desk interface."""
    return r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="theme-color" content="#0b3328">
  <title>CA Desk | Document Assistant</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@600;700;800&display=swap" rel="stylesheet">
  <script src="https://cdn.jsdelivr.net/npm/marked/marked.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/dompurify@3.2.6/dist/purify.min.js"></script>
  <style>
    /* -----------------------------------------------------------------------
       1. DESIGN TOKENS & RESET
       ----------------------------------------------------------------------- */
    :root {
      --green-950: #092b22;
      --green-900: #0b3328;
      --green-800: #124536;
      --green-700: #0f5c43;
      --green-600: #146c50;
      --green-500: #2b8a67;
      --green-100: #e7f2ec;
      --green-50: #f3f8f5;

      --canvas: #f4f6f5;
      --surface: #ffffff;
      --surface-subtle: #f8faf9;
      --table-head: #f0f4f2;

      --ink: #1a2620;
      --ink-secondary: #435249;
      --muted: #68766e;
      --border: #dde3df;
      --border-soft: #eaeeeb;

      --amber-text: #92400e;
      --amber-bg: #fef3c7;
      --amber-border: #fde68a;

      --green-text: #166534;
      --green-bg: #dcfce7;
      --green-border: #bbf7d0;

      --completed-text: #065f46;
      --completed-bg: #d1fae5;
      --completed-border: #a7f3d0;

      --blue-text: #075985;
      --blue-bg: #e0f2fe;
      --blue-border: #bae6fd;

      --red-text: #991b1b;
      --red-bg: #fee2e2;
      --red-border: #fecaca;

      --failed-text: #7f1d1d;
      --failed-bg: #fecaca;
      --failed-border: #f87171;

      --neutral-text: #47554d;
      --neutral-bg: #f1f4f2;
      --neutral-border: #dce3df;

      --radius-sm: 4px;
      --radius-md: 6px;
      --radius-lg: 8px;
      --radius-xl: 10px;

      --shadow-xs: 0 1px 2px rgba(11, 51, 40, 0.04);
      --shadow-sm: 0 1px 3px rgba(11, 51, 40, 0.06), 0 4px 12px rgba(11, 51, 40, 0.03);
      --shadow-drawer: 8px 0 28px rgba(5, 22, 17, 0.24);
    }

    *,
    *::before,
    *::after {
      box-sizing: border-box;
    }

    html,
    body {
      width: 100%;
      max-width: 100%;
      height: 100%;
      margin: 0;
      padding: 0;
      overflow: hidden;
    }

    body {
      font-family: "DM Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif;
      font-size: 14px;
      line-height: 1.5;
      color: var(--ink);
      background: var(--canvas);
      -webkit-font-smoothing: antialiased;
    }

    button,
    input,
    textarea {
      font: inherit;
      color: inherit;
    }

    button {
      -webkit-tap-highlight-color: transparent;
    }

    svg {
      display: block;
      flex-shrink: 0;
    }

    :focus-visible {
      outline: 2px solid var(--green-500);
      outline-offset: 2px;
    }

    /* -----------------------------------------------------------------------
       2. APP SHELL & SIDEBAR
       ----------------------------------------------------------------------- */
    .app {
      width: 100%;
      height: 100vh;
      height: 100dvh;
      min-height: 0;
      display: grid;
      grid-template-columns: 260px minmax(0, 1fr);
      overflow: hidden;
    }

    .sidebar {
      height: 100vh;
      height: 100dvh;
      min-height: 0;
      background: var(--green-900);
      color: #f3f7f4;
      display: flex;
      flex-direction: column;
      padding: 18px 14px 14px;
      overflow-y: auto;
      border-right: 1px solid rgba(255, 255, 255, 0.08);
      scrollbar-width: thin;
      scrollbar-color: rgba(255, 255, 255, 0.18) transparent;
    }

    .brand {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 2px 6px 18px;
      border-bottom: 1px solid rgba(255, 255, 255, 0.1);
    }

    .brand-main {
      display: flex;
      align-items: center;
      gap: 11px;
      min-width: 0;
    }

    .brand-logo {
      width: 38px;
      height: 38px;
      flex: 0 0 38px;
      border-radius: var(--radius-lg);
      background: #f0f7f3;
      color: var(--green-900);
      display: grid;
      place-items: center;
      font-family: "Manrope", sans-serif;
      font-size: 16px;
      font-weight: 800;
      letter-spacing: -0.04em;
    }

    .brand-title {
      font-family: "Manrope", sans-serif;
      font-size: 16px;
      font-weight: 800;
      line-height: 1.2;
      color: #ffffff;
    }

    .brand-sub {
      font-size: 11px;
      color: #abc1b6;
      margin-top: 2px;
      white-space: nowrap;
    }

    .drawer-close {
      display: none;
      width: 32px;
      height: 32px;
      border: 1px solid rgba(255, 255, 255, 0.16);
      border-radius: var(--radius-md);
      background: transparent;
      color: #e2ede7;
      align-items: center;
      justify-content: center;
      cursor: pointer;
    }

    .drawer-close:hover {
      background: rgba(255, 255, 255, 0.08);
    }

    .nav-label {
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.1em;
      text-transform: uppercase;
      color: #8ca89a;
      margin: 22px 10px 8px;
    }

    .nav {
      display: grid;
      gap: 3px;
    }

    .nav-item {
      position: relative;
      width: 100%;
      border: 0;
      background: transparent;
      color: #d4e2da;
      text-align: left;
      display: flex;
      align-items: center;
      gap: 11px;
      padding: 10px 12px;
      border-radius: var(--radius-md);
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
      transition: background-color 0.15s ease, color 0.15s ease;
    }

    .nav-item:hover {
      background: rgba(255, 255, 255, 0.07);
      color: #ffffff;
    }

    .nav-item.active {
      background: var(--green-800);
      color: #ffffff;
      font-weight: 600;
    }

    .nav-item.active::before {
      content: "";
      position: absolute;
      left: 0;
      top: 7px;
      bottom: 7px;
      width: 3px;
      border-radius: 0 3px 3px 0;
      background: #67c497;
    }

    .nav-icon {
      width: 18px;
      height: 18px;
      display: grid;
      place-items: center;
      flex: 0 0 18px;
      opacity: 0.9;
    }

    .nav-icon svg {
      width: 17px;
      height: 17px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.75;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .sidebar-spacer {
      flex: 1;
      min-height: 20px;
    }

    .firm-card {
      border: 1px solid rgba(255, 255, 255, 0.12);
      background: rgba(255, 255, 255, 0.05);
      border-radius: var(--radius-lg);
      padding: 10px 11px;
      display: flex;
      align-items: center;
      gap: 10px;
      color: #ffffff;
      width: 100%;
    }

    .firm-symbol {
      width: 32px;
      height: 32px;
      flex: 0 0 32px;
      border-radius: var(--radius-md);
      background: rgba(255, 255, 255, 0.1);
      display: grid;
      place-items: center;
      color: #cfe4d8;
    }

    .firm-symbol svg {
      width: 16px;
      height: 16px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.75;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .firm-meta {
      min-width: 0;
      flex: 1;
    }

    .firm-name {
      font-size: 12px;
      font-weight: 700;
      color: #ffffff;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .firm-caption {
      font-size: 11px;
      color: #aac0b4;
      margin-top: 1px;
    }

    .profile {
      display: flex;
      align-items: center;
      gap: 10px;
      margin-top: 12px;
      padding: 12px 4px 2px;
      border-top: 1px solid rgba(255, 255, 255, 0.1);
    }

    .profile-avatar {
      width: 32px;
      height: 32px;
      flex: 0 0 32px;
      display: grid;
      place-items: center;
      border-radius: var(--radius-md);
      background: #e1efe7;
      color: var(--green-900);
      font-family: "Manrope", sans-serif;
      font-size: 11px;
      font-weight: 800;
    }

    .profile-meta {
      min-width: 0;
      flex: 1;
    }

    .profile-name {
      font-size: 12px;
      font-weight: 600;
      color: #f4f8f5;
    }

    .profile-role {
      font-size: 11px;
      color: #a3baae;
      margin-top: 1px;
    }

    .mobile-overlay {
      display: none;
    }

    /* -----------------------------------------------------------------------
       3. MAIN WORKSPACE & TOPBAR
       ----------------------------------------------------------------------- */
    .main {
      height: 100vh;
      height: 100dvh;
      min-height: 0;
      min-width: 0;
      display: flex;
      flex-direction: column;
      overflow: hidden;
      background: var(--canvas);
    }

    .topbar {
      min-height: 64px;
      flex: 0 0 auto;
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 10px clamp(14px, 2.4vw, 32px);
      gap: 12px;
    }

    .topbar-left {
      display: flex;
      align-items: center;
      gap: 12px;
      min-width: 0;
    }

    .mobile-menu {
      display: none;
      width: 36px;
      height: 36px;
      flex: 0 0 36px;
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      background: var(--surface);
      color: var(--ink);
      align-items: center;
      justify-content: center;
      cursor: pointer;
    }

    .mobile-menu:hover {
      background: var(--surface-subtle);
    }

    .topbar-title-group {
      min-width: 0;
    }

    .page-title {
      font-family: "Manrope", sans-serif;
      font-size: 17px;
      font-weight: 800;
      letter-spacing: -0.02em;
      color: var(--ink);
      line-height: 1.25;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .page-subtitle {
      font-size: 12px;
      color: var(--muted);
      margin-top: 1px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .top-actions {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-shrink: 0;
    }

    .connection {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 5px 10px;
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      background: var(--surface-subtle);
      font-size: 12px;
      font-weight: 600;
      color: var(--ink-secondary);
      white-space: nowrap;
    }

    .connection-dot {
      width: 7px;
      height: 7px;
      flex: 0 0 7px;
      border-radius: 50%;
      background: #1f8a52;
    }

    .connection.offline .connection-dot {
      background: #b91c1c;
    }

    .connection.checking .connection-dot {
      background: #b45309;
    }

    .mobile-menu svg,
    .drawer-close svg {
      width: 17px;
      height: 17px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.8;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    /* -----------------------------------------------------------------------
       4. CONTENT AREA & CONVERSATION FEED
       ----------------------------------------------------------------------- */
    .content {
      flex: 1;
      min-height: 0;
      min-width: 0;
      display: flex;
      flex-direction: column;
      padding: 0 clamp(12px, 2.2vw, 32px) calc(12px + env(safe-area-inset-bottom, 0px));
      overflow: hidden;
    }

    .conversation {
      flex: 1;
      min-height: 0;
      min-width: 0;
      width: 100%;
      max-width: 1120px;
      margin: 0 auto;
      overflow-y: auto;
      overflow-x: hidden;
      overscroll-behavior: contain;
      padding: 18px 4px 20px;
      scroll-behavior: smooth;
      scrollbar-width: thin;
      scrollbar-color: #c5cec8 transparent;
    }

    .conversation::-webkit-scrollbar {
      width: 7px;
    }

    .conversation::-webkit-scrollbar-thumb {
      background: #c3ccc6;
      border-radius: 6px;
    }

    .message-row {
      display: flex;
      align-items: flex-start;
      gap: 11px;
      width: 100%;
      min-width: 0;
      margin: 0 0 18px;
    }

    .message-row.user {
      justify-content: flex-end;
    }

    .assistant-avatar {
      width: 34px;
      height: 34px;
      flex: 0 0 34px;
      border-radius: var(--radius-lg);
      background: var(--green-900);
      color: #ffffff;
      display: grid;
      place-items: center;
      font-family: "Manrope", sans-serif;
      font-size: 11px;
      font-weight: 800;
      letter-spacing: 0.02em;
      margin-top: 2px;
    }

    .assistant-wrap {
      flex: 1;
      min-width: 0;
      max-width: min(100%, 1040px);
    }

    .user-wrap {
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      gap: 4px;
      min-width: 0;
      max-width: min(78%, 720px);
    }

    .user-line {
      display: flex;
      align-items: flex-end;
      gap: 8px;
      min-width: 0;
      max-width: 100%;
    }

    .user-avatar {
      width: 28px;
      height: 28px;
      flex: 0 0 28px;
      border-radius: var(--radius-md);
      background: #e3e9e5;
      color: var(--ink-secondary);
      display: grid;
      place-items: center;
      font-size: 10px;
      font-weight: 700;
      font-family: "Manrope", sans-serif;
    }

    .message-meta {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      margin: 0 0 6px 2px;
      font-size: 11px;
      color: var(--muted);
      font-variant-numeric: tabular-nums;
    }

    .message-meta strong {
      font-size: 12px;
      font-weight: 700;
      color: var(--ink);
    }

    .message-meta.user-meta {
      margin: 0 36px 0 0;
      white-space: nowrap;
      font-size: 11px;
    }

    .bubble {
      min-width: 0;
      width: 100%;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius-xl);
      padding: 14px 16px;
      box-shadow: var(--shadow-xs);
    }

    .user-bubble {
      min-width: 0;
      max-width: 100%;
      background: var(--green-100);
      border: 1px solid #cce0d4;
      border-radius: var(--radius-xl);
      padding: 10px 14px;
      color: #163024;
      font-size: 13.5px;
      line-height: 1.5;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .status-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 2px 8px;
      border-radius: var(--radius-sm);
      border: 1px solid transparent;
      font-size: 10.5px;
      font-weight: 700;
      line-height: 1.3;
      white-space: nowrap;
    }

    .status-chip.success {
      background: var(--completed-bg);
      color: var(--completed-text);
      border-color: var(--completed-border);
    }

    .status-chip.pending {
      background: var(--amber-bg);
      color: var(--amber-text);
      border-color: var(--amber-border);
    }

    .status-chip.error {
      background: var(--red-bg);
      color: var(--red-text);
      border-color: var(--red-border);
    }

    .welcome-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 12px;
    }

    .quick-prompt {
      border: 1px solid var(--border);
      background: var(--surface-subtle);
      color: var(--ink-secondary);
      border-radius: var(--radius-md);
      padding: 6px 11px;
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
      transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
    }

    .quick-prompt:hover {
      border-color: #b7cbc0;
      background: var(--green-50);
      color: var(--green-900);
    }

    /* -----------------------------------------------------------------------
       5. STRUCTURED RESPONSE CARDS & DETAIL LISTS
       ----------------------------------------------------------------------- */
    .response-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
      gap: 12px;
      width: 100%;
      min-width: 0;
    }

    .response-card {
      min-width: 0;
      width: 100%;
      border: 1px solid var(--border);
      border-radius: var(--radius-lg);
      background: var(--surface);
      padding: 12px 14px;
    }

    .response-card.full,
    .response-card:has(.data-table-wrap) {
      grid-column: 1 / -1;
    }

    .card-title {
      display: flex;
      align-items: center;
      gap: 7px;
      font-family: "Manrope", sans-serif;
      font-size: 12.5px;
      font-weight: 700;
      color: var(--ink);
      margin: 0 0 10px;
      padding-bottom: 8px;
      border-bottom: 1px solid var(--border-soft);
    }

    .card-title-icon {
      width: 15px;
      height: 15px;
      color: var(--green-700);
      display: grid;
      place-items: center;
      flex: 0 0 15px;
    }

    .card-title-icon svg {
      width: 14px;
      height: 14px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.9;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .card-section-stack {
      display: flex;
      flex-direction: column;
      gap: 10px;
      min-width: 0;
    }

    .detail-list {
      margin: 0;
      display: grid;
      gap: 0;
    }

    .detail-row {
      display: grid;
      grid-template-columns: minmax(110px, 34%) minmax(0, 1fr);
      gap: 10px;
      padding: 7px 2px;
      border-bottom: 1px solid var(--border-soft);
      font-size: 12.5px;
      line-height: 1.4;
      align-items: start;
    }

    .detail-row:last-child {
      border-bottom: 0;
      padding-bottom: 2px;
    }

    .detail-row:first-child {
      padding-top: 2px;
    }

    .detail-row dt {
      color: var(--muted);
      font-weight: 500;
      overflow-wrap: break-word;
    }

    .detail-row dd {
      margin: 0;
      color: var(--ink);
      font-weight: 500;
      overflow-wrap: anywhere;
      word-break: break-word;
      white-space: pre-wrap;
    }

    .detail-row a {
      color: var(--green-700);
      text-decoration: underline;
      text-underline-offset: 2px;
    }

    /* -----------------------------------------------------------------------
       6. DATA TABLES & HORIZONTAL/VERTICAL SCROLLING
       ----------------------------------------------------------------------- */
    .data-table-wrap {
      width: 100%;
      max-width: 100%;
      max-height: 360px;
      overflow: auto;
      -webkit-overflow-scrolling: touch;
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      background: var(--surface);
      scrollbar-width: thin;
      scrollbar-color: #bcc8c1 #f4f7f5;
    }

    .data-table-wrap::-webkit-scrollbar {
      width: 7px;
      height: 7px;
    }

    .data-table-wrap::-webkit-scrollbar-track {
      background: #f4f7f5;
    }

    .data-table-wrap::-webkit-scrollbar-thumb {
      background: #b9c6be;
      border-radius: 6px;
    }

    .data-table {
      width: 100%;
      border-collapse: separate;
      border-spacing: 0;
      font-size: 12.5px;
      line-height: 1.4;
      color: var(--ink);
      font-variant-numeric: tabular-nums;
    }

    .data-table.cols-4 {
      min-width: 540px;
    }

    .data-table.cols-5 {
      min-width: 620px;
    }

    .data-table.cols-6 {
      min-width: 700px;
    }

    .data-table.cols-wide {
      min-width: 900px;
    }

    .data-table thead th {
      position: sticky;
      top: 0;
      z-index: 2;
      background: var(--table-head);
      color: var(--ink-secondary);
      font-weight: 700;
      font-size: 11.5px;
      letter-spacing: 0.01em;
      text-align: left;
      padding: 9px 12px;
      border-bottom: 1px solid var(--border);
      white-space: nowrap;
    }

    .data-table tbody td {
      padding: 9px 12px;
      border-bottom: 1px solid var(--border-soft);
      vertical-align: middle;
      color: var(--ink);
    }

    .data-table tbody tr:last-child td {
      border-bottom: 0;
    }

    .data-table tbody tr:hover td {
      background: #f7faf8;
    }

    .data-table .cell-nowrap {
      white-space: nowrap;
    }

    .data-table .cell-id {
      font-weight: 600;
      color: var(--green-900);
      white-space: nowrap;
    }

    .data-table .cell-wrap {
      min-width: 160px;
      max-width: 300px;
      white-space: normal;
      overflow-wrap: break-word;
      word-break: normal;
    }

    .data-table .cell-num {
      text-align: right;
      white-space: nowrap;
      font-weight: 600;
      font-variant-numeric: tabular-nums;
    }

    .data-table .cell-code {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 11.5px;
      background: #f2f5f3;
      padding: 2px 6px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border-soft);
      display: inline-block;
      max-width: 240px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      vertical-align: middle;
    }


.missing-value {
  display: inline-block;
  color: #87928b;
  font-size: 12px;
  font-style: italic;
  font-weight: 500;
  white-space: nowrap;
}


    .data-table .col-right {
      text-align: right;
    }

    /* -----------------------------------------------------------------------
       7. STATUS BADGES
       ----------------------------------------------------------------------- */
    .badge {
      display: inline-flex;
      align-items: center;
      padding: 2px 8px;
      border-radius: var(--radius-sm);
      border: 1px solid transparent;
      font-size: 11px;
      font-weight: 600;
      line-height: 1.35;
      white-space: nowrap;
    }

    .badge.pending {
      background: var(--amber-bg);
      color: var(--amber-text);
      border-color: var(--amber-border);
    }

    .badge.verified {
      background: var(--green-bg);
      color: var(--green-text);
      border-color: var(--green-border);
    }

    .badge.completed {
      background: var(--completed-bg);
      color: var(--completed-text);
      border-color: var(--completed-border);
    }

    .badge.submitted {
      background: var(--blue-bg);
      color: var(--blue-text);
      border-color: var(--blue-border);
    }

    .badge.rejected {
      background: var(--red-bg);
      color: var(--red-text);
      border-color: var(--red-border);
    }

    .badge.failed {
      background: var(--failed-bg);
      color: var(--failed-text);
      border-color: var(--failed-border);
    }

    .badge.neutral {
      background: var(--neutral-bg);
      color: var(--neutral-text);
      border-color: var(--neutral-border);
    }

    /* -----------------------------------------------------------------------
       8. PROSE & MARKDOWN FALLBACK
       ----------------------------------------------------------------------- */
    .plain-response {
      font-size: 13.5px;
      line-height: 1.6;
      color: var(--ink-secondary);
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .plain-response p {
      margin: 0 0 8px;
    }

    .plain-response p:last-child {
      margin-bottom: 0;
    }

    .plain-response h1,
    .plain-response h2,
    .plain-response h3,
    .plain-response h4 {
      font-family: "Manrope", sans-serif;
      font-size: 13.5px;
      font-weight: 700;
      color: var(--ink);
      margin: 12px 0 6px;
    }

    .plain-response ul,
    .plain-response ol {
      padding-left: 20px;
      margin: 6px 0;
    }

    .plain-response li {
      margin: 3px 0;
    }

    .plain-response strong {
      color: var(--ink);
      font-weight: 600;
    }

    .plain-response code {
      background: #eff3f0;
      padding: 1px 5px;
      border-radius: var(--radius-sm);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
      color: var(--green-900);
    }

    .plain-response pre {
      margin: 8px 0;
      padding: 12px;
      border-radius: var(--radius-md);
      background: #172620;
      color: #edf4f0;
      overflow-x: auto;
      font-size: 12px;
      line-height: 1.5;
    }

    .plain-response pre code {
      background: transparent;
      color: inherit;
      padding: 0;
      font-size: inherit;
    }

    .plain-response blockquote {
      margin: 8px 0;
      padding: 6px 12px;
      border-left: 3px solid var(--green-500);
      background: var(--green-50);
      color: var(--ink-secondary);
      border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
    }

    .plain-response a {
      color: var(--green-700);
      text-decoration: underline;
      text-underline-offset: 2px;
    }

    /* -----------------------------------------------------------------------
       9. HUMAN APPROVAL CARD
       ----------------------------------------------------------------------- */
    .approval-card {
      margin: 0 0 18px 45px;
      max-width: 780px;
      border: 1px solid #e6d4a4;
      border-left: 3px solid #c2820a;
      border-radius: var(--radius-lg);
      background: #fffdf7;
      padding: 14px 16px;
      box-shadow: var(--shadow-xs);
    }

    .approval-card.resolved {
      border-color: var(--border);
      border-left-color: var(--green-600);
      background: var(--surface-subtle);
    }

    .approval-card.resolved.rejected {
      border-left-color: #b91c1c;
    }

    .approval-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
      margin-bottom: 6px;
    }

    .approval-heading {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      font-family: "Manrope", sans-serif;
      font-size: 13px;
      font-weight: 700;
      color: #7c4a03;
    }

    .approval-card.resolved .approval-heading {
      color: var(--ink);
    }

    .approval-heading svg {
      width: 15px;
      height: 15px;
      stroke: currentColor;
      fill: none;
      stroke-width: 2;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .approval-copy {
      font-size: 12.5px;
      color: #6b5f47;
      line-height: 1.5;
      margin: 0 0 10px;
    }

    .approval-note {
      margin-top: 8px;
      font-size: 11.5px;
      color: var(--muted);
    }

    .approval-details {
      border: 1px solid #ece3c9;
      border-radius: var(--radius-md);
      background: var(--surface);
      padding: 10px 12px;
    }

    .approval-card.resolved .approval-details {
      border-color: var(--border);
    }

    .approval-actions {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      margin-top: 12px;
    }

    .btn-approve,
    .btn-reject {
      min-height: 36px;
      padding: 0 15px;
      border-radius: var(--radius-md);
      font-size: 12.5px;
      font-weight: 600;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: background-color 0.15s ease, opacity 0.15s ease;
    }

    .btn-approve {
      border: 1px solid var(--green-700);
      background: var(--green-700);
      color: #ffffff;
    }

    .btn-approve:hover:not(:disabled) {
      background: var(--green-800);
    }

    .btn-reject {
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--ink-secondary);
    }

    .btn-reject:hover:not(:disabled) {
      background: var(--red-bg);
      border-color: var(--red-border);
      color: var(--red-text);
    }

    .btn-approve:disabled,
    .btn-reject:disabled {
      opacity: 0.55;
      cursor: not-allowed;
    }

    /* -----------------------------------------------------------------------
       10. COMPOSER & TYPING INDICATOR
       ----------------------------------------------------------------------- */
    .composer-shell {
      flex: 0 0 auto;
      width: 100%;
      max-width: 1120px;
      margin: 0 auto;
    }

    .notice {
      min-height: 18px;
      padding: 2px 4px 4px;
      font-size: 11.5px;
      color: var(--muted);
    }

    .composer-area {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius-xl);
      box-shadow: var(--shadow-sm);
      padding: 6px 8px;
      display: flex;
      align-items: flex-end;
      gap: 8px;
    }

    .composer-area:focus-within {
      border-color: #93b8a5;
    }

    .attach-button {
      width: 36px;
      height: 36px;
      flex: 0 0 36px;
      border: 0;
      border-radius: var(--radius-md);
      background: transparent;
      color: var(--muted);
      display: grid;
      place-items: center;
      cursor: not-allowed;
      opacity: 0.7;
    }

    .attach-button svg {
      width: 18px;
      height: 18px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.8;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .composer-form {
      display: flex;
      align-items: flex-end;
      gap: 8px;
      flex: 1;
      min-width: 0;
    }

    .message-input {
      flex: 1;
      min-width: 0;
      min-height: 36px;
      max-height: 132px;
      border: 0;
      outline: 0;
      resize: none;
      background: transparent;
      color: var(--ink);
      font-size: 14px;
      line-height: 1.45;
      padding: 7px 4px;
      overflow-y: auto;
    }

    .message-input::placeholder {
      color: #829088;
    }

    .message-input:disabled {
      opacity: 0.65;
      cursor: not-allowed;
    }

    .send-button {
      height: 36px;
      padding: 0 14px;
      flex: 0 0 auto;
      border: 0;
      border-radius: var(--radius-md);
      background: var(--green-700);
      color: #ffffff;
      font-size: 12.5px;
      font-weight: 600;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      cursor: pointer;
      transition: background-color 0.15s ease, opacity 0.15s ease;
    }

    .send-button svg {
      width: 15px;
      height: 15px;
      stroke: currentColor;
      fill: none;
      stroke-width: 2;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .send-button:hover:not(:disabled) {
      background: var(--green-800);
    }

    .send-button:disabled {
      opacity: 0.55;
      cursor: not-allowed;
    }

    .typing {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 3px 2px;
    }

    .typing span {
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: #6c8f7b;
      animation: pulse 1.1s infinite ease-in-out;
    }

    .typing span:nth-child(2) {
      animation-delay: 0.16s;
    }

    .typing span:nth-child(3) {
      animation-delay: 0.32s;
    }

    @keyframes pulse {
      0%, 70%, 100% {
        opacity: 0.35;
      }
      35% {
        opacity: 1;
      }
    }

    @media (prefers-reduced-motion: reduce) {
      .conversation {
        scroll-behavior: auto;
      }
      .typing span {
        animation: none;
        opacity: 0.7;
      }
      .sidebar,
      .nav-item,
      .quick-prompt,
      .btn-approve,
      .btn-reject,
      .send-button {
        transition: none;
      }
    }

    /* -----------------------------------------------------------------------
       11. RESPONSIVE BREAKPOINTS
       ----------------------------------------------------------------------- */
    @media (max-width: 1080px) {
      .app {
        grid-template-columns: 232px minmax(0, 1fr);
      }

      .sidebar {
        padding-left: 12px;
        padding-right: 12px;
      }

      .user-wrap {
        max-width: 86%;
      }
    }

    @media (max-width: 768px) {
      .app {
        grid-template-columns: 1fr;
      }

      .sidebar {
        position: fixed;
        inset: 0 auto 0 0;
        z-index: 40;
        width: 276px;
        max-width: 84vw;
        transform: translateX(-105%);
        transition: transform 0.2s ease;
        box-shadow: var(--shadow-drawer);
      }

      .sidebar.open {
        transform: translateX(0);
      }

      .drawer-close {
        display: inline-flex;
      }

      .mobile-overlay.show {
        display: block;
        position: fixed;
        inset: 0;
        z-index: 35;
        background: rgba(6, 24, 18, 0.42);
      }

      .mobile-menu {
        display: inline-flex;
      }

      .topbar {
        min-height: 58px;
        padding: 8px 12px;
      }

      .page-title {
        font-size: 15px;
      }

      .page-subtitle {
        font-size: 11px;
        max-width: 48vw;
      }

      .connection {
        padding: 4px 8px;
        font-size: 11px;
      }

      .content {
        padding: 0 10px calc(10px + env(safe-area-inset-bottom, 0px));
      }

      .conversation {
        padding: 14px 2px 16px;
      }

      .message-row {
        gap: 8px;
        margin-bottom: 14px;
      }

      .assistant-avatar {
        width: 30px;
        height: 30px;
        flex-basis: 30px;
        font-size: 10px;
      }

      .bubble {
        padding: 11px 12px;
      }

      .response-grid {
        grid-template-columns: 1fr;
        gap: 9px;
      }

      .response-card {
        padding: 10px 11px;
      }

      .detail-row {
        grid-template-columns: 1fr;
        gap: 2px;
      }

      .user-wrap {
        max-width: 92%;
      }

      .user-bubble {
        font-size: 13px;
        padding: 9px 12px;
      }

      .approval-card {
        margin-left: 0;
        padding: 12px;
      }

      .data-table {
        font-size: 12px;
      }

      .data-table thead th,
      .data-table tbody td {
        padding: 8px 10px;
      }

      .message-input {
        font-size: 16px;
      }

      .send-label {
        display: none;
      }

      .send-button {
        width: 38px;
        padding: 0;
      }
    }

    @media (max-width: 480px) {
      .page-subtitle {
        display: none;
      }

      .connection-text {
        display: none;
      }

      .connection {
        padding: 6px;
      }

      .content {
        padding-left: 8px;
        padding-right: 8px;
      }

      .user-wrap {
        max-width: 96%;
      }

      .attach-button {
        width: 30px;
        flex-basis: 30px;
      }

      .composer-area {
        gap: 4px;
        padding: 5px 6px;
      }

      .approval-actions button {
        flex: 1 1 auto;
        justify-content: center;
      }
    }

    @media (max-height: 680px) and (min-width: 769px) {
      .sidebar {
        padding-top: 12px;
      }

      .brand {
        padding-bottom: 12px;
      }

      .nav-label {
        margin-top: 14px;
      }

      .nav-item {
        padding-top: 8px;
        padding-bottom: 8px;
      }
    }
  </style>
</head>
<body>
  <div class="app" id="app">
    <!-- Sidebar / Mobile Navigation Drawer -->
    <aside class="sidebar" id="sidebar" aria-label="Main navigation">
      <div class="brand">
        <div class="brand-main">
          <div class="brand-logo" aria-hidden="true">CA</div>
          <div>
            <div class="brand-title">CA Desk</div>
            <div class="brand-sub">CA Firm Assistant</div>
          </div>
        </div>
        <button class="drawer-close" id="drawerClose" type="button" aria-label="Close navigation">
          <svg viewBox="0 0 24 24"><path d="M18 6 6 18M6 6l12 12"/></svg>
        </button>
      </div>

      <div class="nav-label">Workspace</div>
      <nav class="nav" aria-label="Workspace sections">
        <button class="nav-item active" type="button" data-section="Assistant">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
          </span>
          <span>Assistant</span>
        </button>
        <button class="nav-item" type="button" data-section="Client Records">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></svg>
          </span>
          <span>Client Records</span>
        </button>
        <button class="nav-item" type="button" data-section="Document Tracking">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M9 15l2 2 4-4"/></svg>
          </span>
          <span>Document Tracking</span>
        </button>
        <button class="nav-item" type="button" data-section="Payment Status">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20M6 15h4"/></svg>
          </span>
          <span>Payment Status</span>
        </button>
        <button class="nav-item" type="button" data-section="Follow-ups">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18M8 14h3M8 18h6"/></svg>
          </span>
          <span>Follow-ups</span>
        </button>
        <button class="nav-item" type="button" data-section="Knowledge Base">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>
          </span>
          <span>Knowledge Base</span>
        </button>
      </nav>

      <div class="sidebar-spacer"></div>

      <div class="firm-card">
        <span class="firm-symbol" aria-hidden="true">
          <svg viewBox="0 0 24 24"><path d="M3 21h18M5 21V7l7-4 7 4v14M9 21v-4h6v4"/></svg>
        </span>
        <div class="firm-meta">
          <div class="firm-name">F001 Â· ABC &amp; Co. LLP</div>
          <div class="firm-caption">CA Firm Workspace</div>
        </div>
      </div>

      <div class="profile">
        <div class="profile-avatar" aria-hidden="true">ST</div>
        <div class="profile-meta">
          <div class="profile-name">Saiteja T.</div>
          <div class="profile-role">CA Team</div>
        </div>
      </div>
    </aside>

    <div class="mobile-overlay" id="mobileOverlay" aria-hidden="true"></div>

    <!-- Main Workspace -->
    <main class="main">
      <header class="topbar">
        <div class="topbar-left">
          <button class="mobile-menu" id="mobileMenu" type="button" aria-label="Open navigation" aria-controls="sidebar" aria-expanded="false">
            <svg viewBox="0 0 24 24"><path d="M3 6h18M3 12h18M3 18h18"/></svg>
          </button>
          <div class="topbar-title-group">
            <div class="page-title">Document Assistant</div>
            <div class="page-subtitle">ITR/GST document collection, client records and follow-ups</div>
          </div>
        </div>

        <div class="top-actions">
          <div class="connection checking" id="connectionBadge" title="Backend service status">
            <span class="connection-dot" aria-hidden="true"></span>
            <span class="connection-text" id="connectionText">Checking...</span>
          </div>
        </div>
      </header>

      <section class="content">
        <div class="conversation" id="messages" aria-live="polite" aria-relevant="additions">
          <div class="message-row">
            <div class="assistant-avatar" aria-hidden="true">CA</div>
            <div class="assistant-wrap">
              <div class="message-meta">
                <strong>CA Desk Assistant</strong>
                <span>Session ready</span>
                <span class="status-chip success">Ready</span>
              </div>
              <div class="bubble">
                <div class="plain-response">
                  <p>Welcome to <strong>CA Desk</strong>. I can help you review client details, ITR/GST filing requirements, submitted and missing documents, payment records, and client follow-ups.</p>
                  <p>What would you like to check?</p>
                </div>
                <div class="welcome-actions" aria-label="Quick prompts">
                  <button class="quick-prompt" type="button" data-prompt="Show client details and filing requirements for ">Client details</button>
                  <button class="quick-prompt" type="button" data-prompt="List missing documents for ">Missing documents</button>
                  <button class="quick-prompt" type="button" data-prompt="Show payment status for ">Payment status</button>
                  <button class="quick-prompt" type="button" data-prompt="Draft a follow-up reminder for ">Draft follow-up</button>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="composer-shell">
          <div class="notice" id="notice" role="status" aria-live="polite"></div>
          <div class="composer-area">
            <button class="attach-button" type="button" aria-label="Attachments disabled" title="File attachments are not enabled in this interface" disabled>
              <svg viewBox="0 0 24 24"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>
            </button>
            <form class="composer-form" id="chatForm">
              <textarea
                class="message-input"
                id="messageInput"
                rows="1"
                placeholder="Ask about a client, filing requirement, missing document, or payment..."
                maxlength="4000"
                autocomplete="off"
                aria-label="Message"
              ></textarea>
              <button class="send-button" id="sendButton" type="submit" aria-label="Send message" title="Send">
                <svg viewBox="0 0 24 24"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg>
                <span class="send-label">Send</span>
              </button>
            </form>
          </div>
        </div>
      </section>
    </main>
  </div>

  <script>
    /* =========================================================================
       1. DOM REFERENCES & STATE
       ========================================================================= */
    const messages = document.getElementById("messages");
    const input = document.getElementById("messageInput");
    const sendButton = document.getElementById("sendButton");
    const notice = document.getElementById("notice");
    const chatForm = document.getElementById("chatForm");
    const sidebar = document.getElementById("sidebar");
    const overlay = document.getElementById("mobileOverlay");
    const mobileMenu = document.getElementById("mobileMenu");
    const drawerClose = document.getElementById("drawerClose");
    const connectionBadge = document.getElementById("connectionBadge");
    const connectionText = document.getElementById("connectionText");

    const threadId = getOrCreateThreadId();
    let waitingForApproval = false;
    let isSubmitting = false;
    let typingElement = null;

    if (window.marked) {
      marked.setOptions({ breaks: true, gfm: true });
    }

    if (window.DOMPurify && typeof window.DOMPurify.addHook === "function") {
      window.DOMPurify.addHook("afterSanitizeAttributes", (node) => {
        if (node.tagName === "A") {
          const href = node.getAttribute("href") || "";
          if (/^https?:/i.test(href)) {
            node.setAttribute("target", "_blank");
            node.setAttribute("rel", "noopener noreferrer");
          } else if (!/^mailto:/i.test(href)) {
            node.removeAttribute("href");
          }
        }
      });
    }

    const BOLD_KV_RE = /^\s*(?:[-*]\s*|\d+[.)]\s*)?\*\*([^*\n]+?)(?::\*\*|\*\*\s*:)\s*(.*?)\s*$/;
    const PLAIN_KV_RE = /^\s*(?:[-*]\s*|\d+[.)]\s*)?([A-Za-z][A-Za-z0-9\s/()#-]{1,30}):\s+(.*?)\s*$/;
    const STATUS_LINE_RE = /\*\*Status(?::\*\*|\*\*\s*:)\s*([^\n]+)/i;
    const LEADING_STATUS_RE = /^\s*\*\*Status(?::\*\*|\*\*\s*:)\s*[^\n]+\n?/im;

    const SECTION_ICONS = {
      client: '<svg viewBox="0 0 24 24"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/></svg>',
      document: '<svg viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/></svg>',
      missing: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/></svg>',
      payment: '<svg viewBox="0 0 24 24"><rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20M6 15h4"/></svg>',
      followup: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>',
      default: '<svg viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/></svg>'
    };

    const TABLE_SCHEMAS = {
      filing: {
        headers: [
          "Requirement ID",
          "Document Name",
          "Filing Type",
          "Financial Year",
          "Status",
          "Submitted Document",
          "Upload Date",
          "Verification Status"
        ]
      },
      missing: {
        headers: [
          "Requirement ID",
          "Document Name",
          "Filing Type",
          "Financial Year",
          "Status"
        ]
      },
      submitted: {
        headers: [
          "Document Name",
          "File Name",
          "Upload Date",
          "Verification Status"
        ]
      },
      payment: {
        headers: [
          "Payment ID",
          "Amount",
          "Currency",
          "Due Date",
          "Paid Date",
          "Status"
        ]
      }
    };

    const FIELD_ALIASES = {
      "requirement id": "Requirement ID",
      "req id": "Requirement ID",
      "req": "Requirement ID",
      "document requirement id": "Requirement ID",
      "document name": "Document Name",
      "document": "Document Name",
      "doc name": "Document Name",
      "doc": "Document Name",
      "required document": "Document Name",
      "filing type": "Filing Type",
      "filing": "Filing Type",
      "type": "Filing Type",
      "return type": "Filing Type",
      "financial year": "Financial Year",
      "fy": "Financial Year",
      "assessment year": "Financial Year",
      "status": "Status",
      "requirement status": "Status",
      "document status": "Status",
      "payment status": "Status",
      "submitted document": "Submitted Document",
      "submitted doc": "Submitted Document",
      "file name": "File Name",
      "filename": "File Name",
      "file": "File Name",
      "uploaded file": "File Name",
      "upload date": "Upload Date",
      "uploaded": "Upload Date",
      "uploaded on": "Upload Date",
      "submitted date": "Upload Date",
      "submitted on": "Upload Date",
      "date uploaded": "Upload Date",
      "verification status": "Verification Status",
      "verification": "Verification Status",
      "verified status": "Verification Status",
      "payment id": "Payment ID",
      "pay id": "Payment ID",
      "id": "Payment ID",
      "transaction id": "Payment ID",
      "amount": "Amount",
      "fee": "Amount",
      "currency": "Currency",
      "due date": "Due Date",
      "due": "Due Date",
      "due on": "Due Date",
      "paid date": "Paid Date",
      "paid on": "Paid Date",
      "payment date": "Paid Date"
    };

    /* =========================================================================
       2. UTILITIES
       ========================================================================= */
    function getOrCreateThreadId() {
      const storageKey = "ca_agent_thread";
      try {
        const existing = sessionStorage.getItem(storageKey);
        if (existing) {
          return existing;
        }
      } catch {
        // Ignore storage restrictions
      }

      let id;
      if (window.crypto && typeof window.crypto.randomUUID === "function") {
        id = window.crypto.randomUUID();
      } else {
        id = "ca-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
      }

      try {
        sessionStorage.setItem(storageKey, id);
      } catch {
        // Ignore storage restrictions
      }

      return id;
    }

    function escapeHtml(value) {
      return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;"
      }[ch]));
    }

    function stripInlineMarkdown(value) {
      return String(value ?? "")
        .replace(/^\s*`+|`+\s*$/g, "")
        .replace(/\*\*([^*]+)\*\*/g, "$1")
        .replace(/__([^_]+)__/g, "$1")
        .replace(/\*([^*]+)\*/g, "$1")
        .trim();
    }

    function normalizeKey(rawKey) {
      return stripInlineMarkdown(rawKey)
        .toLowerCase()
        .replace(/[:_\-]+/g, " ")
        .replace(/\s+/g, " ")
        .trim();
    }

    function canonicalField(rawKey) {
      const norm = normalizeKey(rawKey);
      return FIELD_ALIASES[norm] || stripInlineMarkdown(rawKey).replace(/:$/, "").trim();
    }

    function formatTimeNow() {
      return new Date().toLocaleTimeString([], {
        hour: "numeric",
        minute: "2-digit"
      });
    }

    function isValidEmail(value) {
      return /^[^\s@<>"]+@[^\s@<>"]+\.[^\s@<>"]+$/.test(String(value || "").trim());
    }

    function scrollLatest() {
      requestAnimationFrame(() => {
        messages.scrollTop = messages.scrollHeight;
      });
    }

    function autoResizeInput() {
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 132) + "px";
    }

    function safeMarkdown(text) {
      const raw = String(text ?? "");
      if (window.marked && window.DOMPurify) {
        return window.DOMPurify.sanitize(window.marked.parse(raw), {
          FORBID_TAGS: ["script", "style", "iframe", "object", "embed", "form", "input"],
          FORBID_ATTR: ["onerror", "onload", "onclick", "onmouseover", "style"],
          ALLOW_DATA_ATTR: false
        });
      }
      return escapeHtml(raw).replace(/\n/g, "<br>");
    }

    /* =========================================================================
       3. STATUS BADGES & SECTION ICONS
       ========================================================================= */
    function getStatusClass(value) {
      const text = String(value || "").trim().toLowerCase();
      if (!text || text === "â€”" || text === "-" || text === "n/a" || text === "none") {
        return "neutral";
      }
      if (/fail|error|unsuccessful/.test(text)) {
        return "failed";
      }
      if (/reject|declin|overdue|cancel/.test(text)) {
        return "rejected";
      }
      if (/not\s+verified|unverified|not\s+submitted|pending|due|awaiting|missing|required|incomplete|partial|in\s+progress/.test(text)) {
        return "pending";
      }
      if (/verified/.test(text)) {
        return "verified";
      }
      if (/completed|complete|paid|approved|success|resolved/.test(text)) {
        return "completed";
      }
      if (/submitted|uploaded|received|sent|simulated/.test(text)) {
        return "submitted";
      }
      return "neutral";
    }

    function statusBadge(value) {
      const clean = stripInlineMarkdown(value);
      if (!clean || clean === "-" || clean === "â€”") {
        return "â€”";
      }
      const cls = getStatusClass(clean);
      return `<span class="badge ${cls}">${escapeHtml(clean)}</span>`;
    }

    function getSectionIcon(title) {
      const t = String(title || "").toLowerCase();
      if (/client|profile|account/.test(t)) return SECTION_ICONS.client;
      if (/missing|outstanding|pending doc/.test(t)) return SECTION_ICONS.missing;
      if (/payment|invoice|fee|billing/.test(t)) return SECTION_ICONS.payment;
      if (/follow|reminder|approval|action/.test(t)) return SECTION_ICONS.followup;
      if (/document|filing|requirement|submitted|upload/.test(t)) return SECTION_ICONS.document;
      return SECTION_ICONS.default;
    }

    function detectTableCategory(title) {
      const t = String(title || "").toLowerCase();
      if (/missing\s+document|outstanding\s+document|pending\s+document/.test(t)) return "missing";
      if (/submitted\s+document|uploaded\s+document|received\s+document/.test(t)) return "submitted";
      if (/filing\s+requirement|document\s+requirement|required\s+document/.test(t)) return "filing";
      if (/payment|billing|invoice/.test(t)) return "payment";
      return null;
    }

    /* =========================================================================
       4. MARKDOWN & STRUCTURED RESPONSE PARSER
       ========================================================================= */
    function parseSections(markdown) {
      const lines = String(markdown || "").replace(/\r/g, "").split("\n");
      const sections = [];
      let current = { title: "", lines: [] };
      let inCodeFence = false;

      for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        const trimmed = line.trim();

        if (/^```/.test(trimmed)) {
          inCodeFence = !inCodeFence;
          current.lines.push(line);
          continue;
        }

        if (!inCodeFence) {
          const headingMatch = line.match(/^#{1,4}\s+(.+?)\s*#*\s*$/);
          if (headingMatch) {
            if (current.title || current.lines.join("").trim()) {
              sections.push(current);
            }
            current = {
              title: stripInlineMarkdown(headingMatch[1]).replace(/:$/, "").trim(),
              lines: []
            };
            continue;
          }

          const boldHeadingMatch = trimmed.match(/^\*\*([^*\n]{2,60})\*\*:?\s*$/);
          if (boldHeadingMatch) {
            const candidate = boldHeadingMatch[1].replace(/:$/, "").trim();
            const prevBlank = i === 0 || !lines[i - 1].trim();
            const nextLine = (lines[i + 1] || "").trim();
            const looksLikeSection =
              prevBlank &&
              nextLine &&
              !/^[-*]\s+\*\*/.test(candidate) &&
              /(client|detail|filing|requirement|submitted|missing|payment|follow|approval|summary|document|record)/i.test(candidate);

            if (looksLikeSection) {
              if (current.title || current.lines.join("").trim()) {
                sections.push(current);
              }
              current = { title: candidate, lines: [] };
              continue;
            }
          }
        }

        current.lines.push(line);
      }

      if (current.title || current.lines.join("").trim()) {
        sections.push(current);
      }

      return sections;
    }

    function splitTableCells(line) {
      let trimmed = line.trim();
      if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
      if (trimmed.endsWith("|") && !trimmed.endsWith("\\|")) trimmed = trimmed.slice(0, -1);

      const cells = [];
      let buffer = "";
      for (let i = 0; i < trimmed.length; i++) {
        if (trimmed[i] === "\\" && trimmed[i + 1] === "|") {
          buffer += "|";
          i++;
        } else if (trimmed[i] === "|") {
          cells.push(buffer.trim());
          buffer = "";
        } else {
          buffer += trimmed[i];
        }
      }
      cells.push(buffer.trim());
      return cells;
    }

    function isTableSeparatorLine(line) {
      const trimmed = line.trim();
      if (!trimmed.includes("|") && !/^:?-{3,}:?$/.test(trimmed)) {
        return false;
      }
      const cells = splitTableCells(trimmed);
      return cells.length >= 2 && cells.every((cell) => /^:?-{2,}:?$/.test(cell));
    }

    function splitIntoBlocks(lines) {
      const blocks = [];
      let i = 0;
      let proseBuffer = [];

      const flushProse = () => {
        if (proseBuffer.length && proseBuffer.some((l) => l.trim())) {
          blocks.push({ type: "prose", lines: proseBuffer });
        }
        proseBuffer = [];
      };

      while (i < lines.length) {
        const line = lines[i];
        const trimmed = line.trim();

        if (/^```/.test(trimmed)) {
          flushProse();
          const codeLines = [line];
          i++;
          while (i < lines.length) {
            codeLines.push(lines[i]);
            if (/^```/.test(lines[i].trim())) {
              i++;
              break;
            }
            i++;
          }
          blocks.push({ type: "code", lines: codeLines });
          continue;
        }

        if (
          trimmed.includes("|") &&
          i + 1 < lines.length &&
          isTableSeparatorLine(lines[i + 1])
        ) {
          flushProse();
          const tableLines = [line, lines[i + 1]];
          i += 2;
          while (i < lines.length && lines[i].trim().includes("|") && lines[i].trim() !== "") {
            tableLines.push(lines[i]);
            i++;
          }
          blocks.push({ type: "table", lines: tableLines });
          continue;
        }

        proseBuffer.push(line);
        i++;
      }

      flushProse();
      return blocks;
    }

    function parseMarkdownTableBlock(tableLines) {
      if (tableLines.length < 2) {
        return null;
      }

      const headers = splitTableCells(tableLines[0]).map((h) => stripInlineMarkdown(h));
      const separators = splitTableCells(tableLines[1]);
      const alignments = headers.map((_, idx) => {
        const sep = separators[idx] || "";
        if (sep.startsWith(":") && sep.endsWith(":")) return "center";
        if (sep.endsWith(":")) return "right";
        return "left";
      });

      const bodyRows = tableLines
        .slice(2)
        .filter((line) => line.trim() && !isTableSeparatorLine(line))
        .map((line) => {
          const cells = splitTableCells(line);
          return headers.map((_, idx) => (cells[idx] !== undefined && cells[idx] !== "" ? cells[idx] : "â€”"));
        });

      if (!headers.length || !bodyRows.length) {
        return null;
      }

      return { headers, rows: bodyRows, alignments };
    }

    function parseAmountAndCurrency(rawAmount, rawCurrency) {
      const amtText = stripInlineMarkdown(rawAmount || "").trim();
      const curText = stripInlineMarkdown(rawCurrency || "").trim();

      if (!amtText || amtText === "â€”") {
        return { amount: "â€”", currency: curText || "â€”" };
      }

      if (curText && curText !== "â€”") {
        return {
          amount: amtText.replace(/^(INR|USD|EUR|GBP|AED|SGD)\s+/i, "").trim() || amtText,
          currency: curText
        };
      }

      const codePrefix = amtText.match(/^(INR|USD|EUR|GBP|AED|SGD)\s+([0-9][0-9,]*(?:\.\d{1,2})?)$/i);
      if (codePrefix) {
        return { amount: codePrefix[2], currency: codePrefix[1].toUpperCase() };
      }

      const codeSuffix = amtText.match(/^([0-9][0-9,]*(?:\.\d{1,2})?)\s+(INR|USD|EUR|GBP|AED|SGD)$/i);
      if (codeSuffix) {
        return { amount: codeSuffix[1], currency: codeSuffix[2].toUpperCase() };
      }

      const symbolMatch = amtText.match(/^([â‚¹$â‚¬Â£])\s*([0-9][0-9,]*(?:\.\d{1,2})?)$/);
      if (symbolMatch) {
        const symbolMap = { "â‚¹": "INR", "$": "USD", "â‚¬": "EUR", "Â£": "GBP" };
        return { amount: symbolMatch[2], currency: symbolMap[symbolMatch[1]] || "â€”" };
      }

      return { amount: amtText, currency: "â€”" };
    }

    function extractPairs(lines) {
      const pairs = [];
      const leftovers = [];

      for (const line of lines) {
        if (!line.trim()) continue;

        const match = line.match(BOLD_KV_RE) || line.match(PLAIN_KV_RE);
        if (match && match[2].trim() && !/^https?$/i.test(match[1].trim())) {
          pairs.push([
            stripInlineMarkdown(match[1]).replace(/:$/, "").trim(),
            match[2].trim()
          ]);
          continue;
        }

        leftovers.push(line);
      }

      return { pairs, leftovers };
    }

    function parseKeyValueRecords(lines, category) {
      const records = [];
      let current = {};
      const notes = [];

      const flush = () => {
        if (Object.keys(current).length > 0) {
          records.push(current);
          current = {};
        }
      };

      for (const rawLine of lines) {
        const trimmed = rawLine.trim();

        if (!trimmed || /^---+$|^\*\*\*+$/.test(trimmed)) {
          flush();
          continue;
        }

        const match = rawLine.match(BOLD_KV_RE) || rawLine.match(PLAIN_KV_RE);
        if (match && !/^https?$/i.test(match[1].trim())) {
          const field = canonicalField(match[1]);
          const value = stripInlineMarkdown(match[2]).trim();

          if (
            Object.prototype.hasOwnProperty.call(current, field) ||
            ((field === "Payment ID" || field === "Requirement ID") && Object.keys(current).length > 0)
          ) {
            flush();
          }

          current[field] = value;
          continue;
        }

        if (Object.keys(current).length === 0) {
          notes.push(rawLine);
        }
      }

      flush();

      const valid = records.filter((rec) => Object.keys(rec).length >= 2);
      if (!valid.length) {
        return null;
      }

      return { records: valid, notes };
    }

    function parseNestedBulletRecords(lines, category) {
      const records = [];
      let current = null;
      const notes = [];

      for (const rawLine of lines) {
        const trimmed = rawLine.trim();
        if (!trimmed) continue;

        const isIndented = /^\s{2,}[-*]\s+/.test(rawLine);
        const isTopBullet = /^(?:[-*]|\d+[.)])\s+/.test(trimmed) && !isIndented;

        if (isTopBullet) {
          const kvCheck = trimmed.match(BOLD_KV_RE);
          if (kvCheck && FIELD_ALIASES[normalizeKey(kvCheck[1])]) {
            return null;
          }

          if (current) records.push(current);
          current = parseSingleBulletToRecord(trimmed, category) || { _raw: trimmed };
          continue;
        }

        if (isIndented && current) {
          const subMatch = trimmed.match(BOLD_KV_RE) || trimmed.match(/^[-*]\s+([^:*\n]+?)\s*:\s*(.+)$/);
          if (subMatch) {
            const field = canonicalField(subMatch[1]);
            current[field] = stripInlineMarkdown(subMatch[2]);
          }
          continue;
        }

        if (!current) {
          notes.push(rawLine);
        }
      }

      if (current) records.push(current);

      const valid = records.filter((r) => {
        const keys = Object.keys(r).filter((k) => k !== "_raw");
        return keys.length >= 2;
      });

      if (!valid.length) {
        return null;
      }

      return { records: valid, notes };
    }

    function parseSingleBulletToRecord(line, category) {
      const cleaned = line.trim().replace(/^(?:[-*]|\d+[.)])\s+/, "").trim();
      if (!cleaned) return null;

      if (cleaned.includes(" | ")) {
        const parts = cleaned.split(/\s*\|\s*/);
        const rec = {};
        for (const part of parts) {
          const kv = part.match(/^\*\*([^*]+?)(?::\*\*|\*\*\s*:)\s*(.*)$/) || part.match(/^([^:*]+?)\s*:\s*(.+)$/);
          if (kv) {
            rec[canonicalField(kv[1])] = stripInlineMarkdown(kv[2]);
          }
        }
        if (Object.keys(rec).length >= 2) {
          return rec;
        }
      }

      if (category === "filing" || category === "missing") {
        const rec = {};
        const reqMatch = cleaned.match(/\b(REQ[-_\s]?\d+[A-Z0-9-]*)\b/i);
        if (reqMatch) rec["Requirement ID"] = reqMatch[1].toUpperCase();

        const parenMatch = cleaned.match(/\*\*([^*]+)\*\*\s*\(([^,)]+),\s*(?:FY\s*)?([^)]+)\)(?:\s*(?:[-â€“â€”:]\s*)(.*))?/i);
        if (parenMatch) {
          rec["Document Name"] = parenMatch[1].trim();
          rec["Filing Type"] = parenMatch[2].trim();
          rec["Financial Year"] = parenMatch[3].replace(/^FY\s*/i, "").trim();

          const rest = (parenMatch[4] || "").trim();
          if (rest) {
            const statusField = rest.match(/status\s*:\s*([^|,;]+)/i);
            const verField = rest.match(/verification(?:\s+status)?\s*:\s*([^|,;]+)/i);
            const dateField = rest.match(/\b(\d{4}-\d{2}-\d{2})\b/);
            const fileField = rest.match(/`([^`]+)`/);
            if (statusField) rec["Status"] = stripInlineMarkdown(statusField[1]);
            else if (!verField && !dateField && !fileField) {
              const cleanedRest = stripInlineMarkdown(rest).replace(/^status\s*:\s*/i, "").trim();
              if (cleanedRest) rec["Status"] = cleanedRest;
            }
            if (verField) rec["Verification Status"] = stripInlineMarkdown(verField[1]);
            if (dateField) rec["Upload Date"] = dateField[1];
            if (fileField) rec["Submitted Document"] = fileField[1];
          }
          return rec;
        }

        const nameMatch = cleaned.match(/\*\*([^*]+)\*\*/);
        if (nameMatch && reqMatch) {
          rec["Document Name"] = nameMatch[1].trim();
          return rec;
        }
        return null;
      }

      if (category === "submitted") {
        const rec = {};
        const nameMatch = cleaned.match(/\*\*([^*]+)\*\*/);
        const fileMatch = cleaned.match(/`([^`]+)`/);
        const dateMatch = cleaned.match(/\b(\d{4}-\d{2}-\d{2})\b/);
        const verMatch = cleaned.match(/\b(Not Verified|Unverified|Verified|Submitted|Uploaded|Pending|Rejected|Approved|Failed)\b/i);

        if (!nameMatch && !fileMatch) return null;
        if (nameMatch) rec["Document Name"] = nameMatch[1].trim();
        if (fileMatch) rec["File Name"] = fileMatch[1].trim();
        if (dateMatch) rec["Upload Date"] = dateMatch[1];
        if (verMatch) rec["Verification Status"] = verMatch[1];
        return Object.keys(rec).length >= 2 ? rec : null;
      }

      if (category === "payment") {
        const rec = {};
        const idMatch = cleaned.match(/\b(PAY[-_\s]?\d+[A-Z0-9-]*)\b/i);
        if (idMatch) rec["Payment ID"] = idMatch[1].toUpperCase();

        const amtMatch = cleaned.match(/(?:INR|USD|EUR|GBP|â‚¹|\$|â‚¬|Â£)\s*[0-9][0-9,]*(?:\.\d{1,2})?/i);
        if (amtMatch) {
          const parsedAmt = parseAmountAndCurrency(amtMatch[0], "");
          rec["Amount"] = parsedAmt.amount;
          rec["Currency"] = parsedAmt.currency;
        }

        const dueMatch = cleaned.match(/due(?:\s+date)?\s*:\s*(\d{4}-\d{2}-\d{2})/i);
        const paidMatch = cleaned.match(/paid(?:\s+date)?\s*:\s*(\d{4}-\d{2}-\d{2})/i);
        const statusMatch = cleaned.match(/\b(Paid|Pending|Overdue|Completed|Failed|Rejected)\b/i);

        if (dueMatch) rec["Due Date"] = dueMatch[1];
        if (paidMatch) rec["Paid Date"] = paidMatch[1];
        if (statusMatch) rec["Status"] = statusMatch[1];

        return Object.keys(rec).length >= 2 ? rec : null;
      }

      return null;
    }

    function mapRecordsToSchema(records, category) {
      const schema = TABLE_SCHEMAS[category];
      if (!schema) return null;

      const rows = records.map((rec) => {
        if (category === "payment") {
          const { amount, currency } = parseAmountAndCurrency(rec["Amount"], rec["Currency"]);
          return [
            rec["Payment ID"] || "â€”",
            amount,
            currency,
            rec["Due Date"] || "â€”",
            rec["Paid Date"] || "â€”",
            rec["Status"] || "â€”"
          ];
        }

        if (category === "filing") {
          return [
            rec["Requirement ID"] || "â€”",
            rec["Document Name"] || "â€”",
            rec["Filing Type"] || "â€”",
            rec["Financial Year"] || "â€”",
            rec["Status"] || "â€”",
            rec["Submitted Document"] || rec["File Name"] || "â€”",
            rec["Upload Date"] || "â€”",
            rec["Verification Status"] || "â€”"
          ];
        }

        if (category === "missing") {
          return [
            rec["Requirement ID"] || "â€”",
            rec["Document Name"] || "â€”",
            rec["Filing Type"] || "â€”",
            rec["Financial Year"] || "â€”",
            rec["Status"] || "â€”"
          ];
        }

        if (category === "submitted") {
          return [
            rec["Document Name"] || "â€”",
            rec["File Name"] || rec["Submitted Document"] || "â€”",
            rec["Upload Date"] || "â€”",
            rec["Verification Status"] || rec["Status"] || "â€”"
          ];
        }

        return schema.headers.map((h) => rec[h] || "â€”");
      });

      return { headers: schema.headers, rows };
    }

    function parseStructuredRows(title, lines) {
      const category = detectTableCategory(title);
      if (!category) return null;

      const nested = parseNestedBulletRecords(lines, category);
      if (nested) {
        const mapped = mapRecordsToSchema(nested.records, category);
        if (mapped) return { ...mapped, notes: nested.notes };
      }

      const kv = parseKeyValueRecords(lines, category);
      if (kv) {
        const mapped = mapRecordsToSchema(kv.records, category);
        if (mapped) return { ...mapped, notes: kv.notes };
      }

      const bulletRecords = [];
      const notes = [];
      for (const rawLine of lines) {
        const trimmed = rawLine.trim();
        if (!trimmed) continue;
        if (/^(?:[-*]|\d+[.)])\s+/.test(trimmed)) {
          const rec = parseSingleBulletToRecord(trimmed, category);
          if (rec) bulletRecords.push(rec);
          else notes.push(rawLine);
        } else {
          notes.push(rawLine);
        }
      }

      if (bulletRecords.length) {
        const mapped = mapRecordsToSchema(bulletRecords, category);
        if (mapped) return { ...mapped, notes };
      }

      return null;
    }

    /* =========================================================================
       5. TABLE, DETAIL & SECTION RENDERERS
       ========================================================================= */
    function getTableWidthClass(columnCount) {
      if (columnCount >= 7) return "cols-wide";
      if (columnCount >= 6) return "cols-6";
      if (columnCount >= 5) return "cols-5";
      return "cols-4";
    }

function renderCellContent(header, rawValue, alignment) {
  const value = stripInlineMarkdown(rawValue);
  const headerLower = String(header || "").toLowerCase();

  const isEmpty =
    !value ||
    value === "â€”" ||
    value === "-" ||
    value.toLowerCase() === "null" ||
    value.toLowerCase() === "none" ||
    value.toLowerCase() === "n/a";

  if (isEmpty) {
    let label = "Not available";

    if (/submitted\s*document|uploaded\s*document|file\s*name/.test(headerLower)) {
      label = "Not submitted";
    } else if (/verification\s*status/.test(headerLower)) {
      label = "Not verified";
    } else if (/requirement\s*id|document\s*id/.test(headerLower)) {
      label = "Not assigned";
    } else if (/status/.test(headerLower)) {
      label = "Not available";
    }

    return `<td class="cell-nowrap"><span class="missing-value">${label}</span></td>`;
  }

  if (/status/.test(headerLower) && !/notes|reason|comment/.test(headerLower) && value.length <= 32) {
    return `<td class="cell-nowrap">${statusBadge(value)}</td>`;
  }

  if (/^(?:requirement|payment|client|thread|transaction|doc(?:ument)?)\s*id$|^id$/.test(headerLower)) {
    return `<td class="cell-id">${escapeHtml(value)}</td>`;
  }

  if (/amount|fee|total|balance/.test(headerLower) || alignment === "right") {
    return `<td class="cell-num">${escapeHtml(value)}</td>`;
  }

  if (/file\s*name|submitted\s*doc/.test(headerLower) && value.includes(".")) {
    return `<td class="cell-nowrap"><span class="cell-code" title="${escapeHtml(value)}">${escapeHtml(value)}</span></td>`;
  }

  if (/date|year|fy|currency|filing\s*type/.test(headerLower)) {
    return `<td class="cell-nowrap">${escapeHtml(value)}</td>`;
  }

  if (/name|description|note|message|reason/.test(headerLower)) {
    return `<td class="cell-wrap">${escapeHtml(value)}</td>`;
  }

  return `<td class="cell-nowrap">${escapeHtml(value)}</td>`;
}


    function renderDataTable(headers, rows, alignments = []) {
      const widthClass = getTableWidthClass(headers.length);
      const headHtml = headers
        .map((header, idx) => {
          const isNumeric = /amount|fee|total|balance/i.test(header) || alignments[idx] === "right";
          return `<th scope="col"${isNumeric ? ' class="col-right"' : ""}>${escapeHtml(header)}</th>`;
        })
        .join("");

      const bodyHtml = rows
        .map((row) => {
          const cells = headers
            .map((header, idx) => renderCellContent(header, row[idx] ?? "â€”", alignments[idx] || "left"))
            .join("");
          return `<tr>${cells}</tr>`;
        })
        .join("");

      return `
        <div class="data-table-wrap">
          <table class="data-table ${widthClass}">
            <thead><tr>${headHtml}</tr></thead>
            <tbody>${bodyHtml}</tbody>
          </table>
        </div>
      `;
    }

    function renderDetailList(pairs) {
      return `
        <dl class="detail-list">
          ${pairs.map(([key, rawVal]) => {
            const cleanVal = stripInlineMarkdown(rawVal);
            let valueHtml;

            if (/email/i.test(key) && isValidEmail(cleanVal)) {
              const safeEmail = escapeHtml(cleanVal);
              valueHtml = `<a href="mailto:${safeEmail}">${safeEmail}</a>`;
            } else if (/status/i.test(key) && cleanVal.length <= 32) {
              valueHtml = statusBadge(cleanVal);
            } else {
              valueHtml = escapeHtml(cleanVal || "â€”");
            }

            return `
              <div class="detail-row">
                <dt>${escapeHtml(key)}</dt>
                <dd>${valueHtml}</dd>
              </div>
            `;
          }).join("")}
        </dl>
      `;
    }

    function renderMixedBlocks(lines) {
      const blocks = splitIntoBlocks(lines);
      let hasTable = false;

      const htmlParts = blocks.map((block) => {
        if (block.type === "table") {
          const parsed = parseMarkdownTableBlock(block.lines);
          if (parsed) {
            hasTable = true;
            return renderDataTable(parsed.headers, parsed.rows, parsed.alignments);
          }
        }
        return `<div class="plain-response">${safeMarkdown(block.lines.join("\n"))}</div>`;
      });

      return {
        html: `<div class="card-section-stack">${htmlParts.join("")}</div>`,
        hasTable
      };
    }

    function renderSection(section) {
      const title = section.title || "Details";
      const blocks = splitIntoBlocks(section.lines);
      const hasMarkdownTable = blocks.some((b) => b.type === "table");
      let bodyHtml = "";
      let fullWidth = false;

      if (hasMarkdownTable) {
        const rendered = renderMixedBlocks(section.lines);
        bodyHtml = rendered.html;
        fullWidth = rendered.hasTable;
      } else {
        const structured = parseStructuredRows(title, section.lines);
        if (structured && structured.rows.length) {
          const parts = [];
          if (structured.notes && structured.notes.some((l) => l.trim())) {
            parts.push(`<div class="plain-response">${safeMarkdown(structured.notes.join("\n"))}</div>`);
          }
          parts.push(renderDataTable(structured.headers, structured.rows));
          bodyHtml = `<div class="card-section-stack">${parts.join("")}</div>`;
          fullWidth = true;
        } else {
          const { pairs, leftovers } = extractPairs(section.lines);
          if (pairs.length >= 2) {
            const parts = [];
            if (leftovers.some((l) => l.trim())) {
              parts.push(`<div class="plain-response">${safeMarkdown(leftovers.join("\n"))}</div>`);
            }
            parts.push(renderDetailList(pairs));
            bodyHtml = `<div class="card-section-stack">${parts.join("")}</div>`;
            fullWidth = /follow|approval|message/i.test(title) && pairs.some(([k]) => /message|body|content/i.test(k));
          } else {
            bodyHtml = `<div class="plain-response">${safeMarkdown(section.lines.join("\n"))}</div>`;
          }
        }
      }

      return `
        <section class="response-card${fullWidth ? " full" : ""}">
          <h3 class="card-title">
            <span class="card-title-icon" aria-hidden="true">${getSectionIcon(title)}</span>
            <span>${escapeHtml(title)}</span>
          </h3>
          ${bodyHtml}
        </section>
      `;
    }

    function renderAssistant(text) {
      const cleaned = String(text || "").replace(LEADING_STATUS_RE, "");
      const sections = parseSections(cleaned);

      if (sections.length > 1 || (sections.length === 1 && sections[0].title)) {
        return `<div class="response-grid">${sections.map(renderSection).join("")}</div>`;
      }

      const rendered = renderMixedBlocks(cleaned.split("\n"));
      return rendered.html;
    }

    /* =========================================================================
       6. MESSAGE & TYPING INDICATOR UI
       ========================================================================= */
    function resolveMessageStatus(text, overrideStatus, requiresApproval) {
      if (requiresApproval || overrideStatus === "pending") {
        return { cls: "pending", label: "Approval required" };
      }
      if (overrideStatus === "error") {
        return { cls: "error", label: "Error" };
      }

      const match = String(text || "").match(STATUS_LINE_RE);
      if (match) {
        const label = stripInlineMarkdown(match[1]);
        const cls = getStatusClass(label);
        if (cls === "pending") return { cls: "pending", label };
        if (cls === "rejected" || cls === "failed") return { cls: "error", label };
        return { cls: "success", label };
      }

      return { cls: "success", label: "Success" };
    }

    function addMessage(text, type, options = {}) {
      const row = document.createElement("div");
      row.className = "message-row" + (type === "user" ? " user" : "");

      if (type === "user") {
        const wrap = document.createElement("div");
        wrap.className = "user-wrap";

        const line = document.createElement("div");
        line.className = "user-line";

        const bubble = document.createElement("div");
        bubble.className = "user-bubble";
        bubble.textContent = String(text ?? "");

        const avatar = document.createElement("div");
        avatar.className = "user-avatar";
        avatar.setAttribute("aria-hidden", "true");
        avatar.textContent = "ST";

        const meta = document.createElement("div");
        meta.className = "message-meta user-meta";
        meta.textContent = formatTimeNow();

        line.append(bubble, avatar);
        wrap.append(line, meta);
        row.append(wrap);
      } else {
        const avatar = document.createElement("div");
        avatar.className = "assistant-avatar";
        avatar.setAttribute("aria-hidden", "true");
        avatar.textContent = "CA";

        const wrap = document.createElement("div");
        wrap.className = "assistant-wrap";

        const meta = document.createElement("div");
        meta.className = "message-meta";

        const name = document.createElement("strong");
        name.textContent = "CA Desk Assistant";

        const time = document.createElement("span");
        time.textContent = formatTimeNow();

        const statusInfo = resolveMessageStatus(
          text,
          options.status,
          Boolean(options.requiresApproval)
        );
        const statusEl = document.createElement("span");
        statusEl.className = "status-chip " + statusInfo.cls;
        statusEl.textContent = statusInfo.label;

        meta.append(name, time, statusEl);

        const bubble = document.createElement("div");
        bubble.className = "bubble";
        bubble.innerHTML = renderAssistant(text);

        wrap.append(meta, bubble);
        row.append(avatar, wrap);
      }

      messages.appendChild(row);
      scrollLatest();
      return row;
    }

    function showTyping() {
      removeTyping();
      typingElement = document.createElement("div");
      typingElement.className = "message-row";
      typingElement.innerHTML = `
        <div class="assistant-avatar" aria-hidden="true">CA</div>
        <div class="assistant-wrap">
          <div class="message-meta">
            <strong>CA Desk Assistant</strong>
            <span>Working...</span>
          </div>
          <div class="bubble">
            <span class="typing" aria-label="Processing request">
              <span></span><span></span><span></span>
            </span>
          </div>
        </div>
      `;
      messages.appendChild(typingElement);
      scrollLatest();
    }

    function removeTyping() {
      if (typingElement) {
        typingElement.remove();
        typingElement = null;
      }
    }

    function setBusy(busy) {
      sendButton.disabled = busy;
      input.disabled = busy;
    }

    /* =========================================================================
       7. API COMMUNICATION & HEALTH CHECK
       ========================================================================= */
    async function checkHealth() {
      try {
        const response = await fetch("/health", { cache: "no-store" });
        const data = await response.json();
        if (response.ok && data && data.ok) {
          connectionBadge.className = "connection";
          connectionText.textContent = "Agent Connected";
          return;
        }
      } catch {
        // Fall through to offline state
      }
      connectionBadge.className = "connection offline";
      connectionText.textContent = "Disconnected";
    }

    function extractErrorDetail(data, status) {
      if (data && typeof data.detail === "string") {
        return data.detail;
      }
      if (data && Array.isArray(data.detail)) {
        const joined = data.detail
          .map((item) => (item && item.msg ? item.msg : JSON.stringify(item)))
          .join("; ");
        if (joined) return joined;
      }
      return `Request failed (${status})`;
    }

    async function readResponse(response) {
      const raw = await response.text();
      let data;

      try {
        data = JSON.parse(raw);
      } catch {
        throw new Error(
          response.ok
            ? "The server returned an invalid response."
            : `Server error (${response.status}). Check backend logs.`
        );
      }

      if (!response.ok) {
        throw new Error(extractErrorDetail(data, response.status));
      }

      return data;
    }

    async function sendMessage(messageOverride = null) {
      const message = (messageOverride ?? input.value).trim();

      if (!message || waitingForApproval || isSubmitting) {
        return;
      }

      isSubmitting = true;
      addMessage(message, "user");
      input.value = "";
      autoResizeInput();
      setBusy(true);
      notice.textContent = "Processing request...";
      showTyping();

      try {
        const response = await fetch("/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            thread_id: threadId,
            message
          })
        });

        const result = await readResponse(response);
        removeTyping();

        addMessage(
          result.reply || result.message || "No response was returned.",
          "agent",
          {
            status: result.status,
            requiresApproval: Boolean(result.requires_approval && result.pending_action)
          }
        );

        if (result.requires_approval && result.pending_action) {
          showApproval(result.pending_action);
        }
      } catch (error) {
        removeTyping();
        addMessage(
          "I could not complete that request. " + error.message,
          "agent",
          { status: "error" }
        );
      } finally {
        isSubmitting = false;
        notice.textContent = "";
        setBusy(waitingForApproval);
        if (!waitingForApproval) {
          input.focus();
        }
      }
    }

    /* =========================================================================
       8. HUMAN APPROVAL WORKFLOW
       ========================================================================= */
    function formatActionValue(value) {
      if (typeof value === "string") return value;
      try {
        return JSON.stringify(value, null, 2);
      } catch {
        return String(value);
      }
    }

    function buildApprovalRows(action) {
      const args = action && typeof action.args === "object" && action.args !== null
        ? action.args
        : {};
      const source = { ...args, ...action };
      const rows = [];

      const actionName = source.name || source.tool || source.type || "Requested action";
      rows.push(["Action", formatActionValue(actionName)]);

      const recipient = source.to || source.recipient || source.email || source.client_email;
      if (recipient) {
        rows.push(["Recipient", formatActionValue(recipient)]);
      }

      const proposedMessage = source.text || source.message || source.body || source.content;
      if (proposedMessage) {
        rows.push(["Proposed Message", formatActionValue(proposedMessage)]);
      }

      const subject = source.subject;
      if (subject) {
        rows.push(["Subject", formatActionValue(subject)]);
      }

      const excludedKeys = new Set([
        "id", "name", "tool", "type", "args",
        "to", "recipient", "email", "client_email",
        "text", "message", "body", "content", "subject"
      ]);

      Object.entries(source).forEach(([key, value]) => {
        if (excludedKeys.has(key) || value === undefined || value === null || value === "") {
          return;
        }
        rows.push([canonicalField(key), formatActionValue(value)]);
      });

      if (action && action.id) {
        rows.push(["Action ID", formatActionValue(action.id)]);
      }

      return rows;
    }

    function showApproval(action) {
      waitingForApproval = true;
      setBusy(true);

      const card = document.createElement("section");
      card.className = "approval-card";
      card.setAttribute("aria-label", "Action approval required");

      const detailPairs = buildApprovalRows(action);
      card.innerHTML = `
        <div class="approval-header">
          <div class="approval-heading">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 9v4M12 17h.01"/><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/></svg>
            <span>Approval Required</span>
          </div>
          <span class="badge pending">Pending review</span>
        </div>
        <p class="approval-copy">
          Review the recipient and proposed message below. This action will not run until you explicitly approve it.
        </p>
        <div class="approval-details">
          ${renderDetailList(detailPairs)}
        </div>
        <p class="approval-note">
          Note: Approving executes the configured tool workflow. If a tool runs in demo mode, the message is simulated and not externally sent.
        </p>
        <div class="approval-actions">
          <button class="btn-approve" type="button">Approve action</button>
          <button class="btn-reject" type="button">Reject</button>
        </div>
      `;

      const approveBtn = card.querySelector(".btn-approve");
      const rejectBtn = card.querySelector(".btn-reject");

      approveBtn.addEventListener("click", () => decideApproval(true, card));
      rejectBtn.addEventListener("click", () => decideApproval(false, card));

      messages.appendChild(card);
      scrollLatest();
    }

    function markApprovalResolved(card, approved) {
      card.classList.add("resolved");
      if (!approved) {
        card.classList.add("rejected");
      }

      const headingSpan = card.querySelector(".approval-heading span");
      if (headingSpan) {
        headingSpan.textContent = approved ? "Approved by user" : "Rejected by user";
      }

      const badge = card.querySelector(".approval-header .badge");
      if (badge) {
        badge.className = "badge " + (approved ? "completed" : "rejected");
        badge.textContent = approved ? "Approved" : "Rejected";
      }

      const actionsEl = card.querySelector(".approval-actions");
      if (actionsEl) {
        actionsEl.remove();
      }
    }

    async function decideApproval(approve, card) {
      const buttons = card.querySelectorAll("button");
      buttons.forEach((btn) => {
        btn.disabled = true;
      });

      notice.textContent = approve ? "Processing approval..." : "Recording rejection...";
      showTyping();

      try {
        const response = await fetch("/approve", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            thread_id: threadId,
            approve
          })
        });

        const result = await readResponse(response);
        removeTyping();
        markApprovalResolved(card, approve);

        addMessage(
          approve ? "Approved the requested action." : "Rejected the requested action.",
          "user"
        );

        if (result.reply || result.message) {
          addMessage(
            result.reply || result.message,
            "agent",
            {
              status: approve ? result.status : "success",
              requiresApproval: Boolean(result.requires_approval && result.pending_action)
            }
          );
        }

        if (result.requires_approval && result.pending_action) {
          showApproval(result.pending_action);
          return;
        }

        waitingForApproval = false;
        setBusy(false);
        input.focus();
      } catch (error) {
        removeTyping();
        addMessage(
          "The approval request could not be completed. " + error.message,
          "agent",
          { status: "error" }
        );
        buttons.forEach((btn) => {
          btn.disabled = false;
        });
      } finally {
        notice.textContent = "";
      }
    }

    /* =========================================================================
       9. NAVIGATION & EVENT LISTENERS
       ========================================================================= */
    function openMenu() {
      sidebar.classList.add("open");
      overlay.classList.add("show");
      mobileMenu.setAttribute("aria-expanded", "true");
    }

    function closeMenu() {
      sidebar.classList.remove("open");
      overlay.classList.remove("show");
      mobileMenu.setAttribute("aria-expanded", "false");
    }

    chatForm.addEventListener("submit", (event) => {
      event.preventDefault();
      sendMessage();
    });

    input.addEventListener("input", autoResizeInput);

    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        sendMessage();
      }
    });

    mobileMenu.addEventListener("click", openMenu);
    drawerClose.addEventListener("click", closeMenu);
    overlay.addEventListener("click", closeMenu);

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && sidebar.classList.contains("open")) {
        closeMenu();
      }
    });

    document.querySelectorAll(".nav-item").forEach((button) => {
      button.addEventListener("click", () => {
        document.querySelectorAll(".nav-item").forEach((item) => {
          item.classList.remove("active");
        });
        button.classList.add("active");
        closeMenu();

        const section = button.dataset.section;
        if (section && section !== "Assistant" && !waitingForApproval) {
          input.value = `Help me with ${section.toLowerCase()}`;
          autoResizeInput();
          input.focus();
        }
      });
    });

    document.querySelectorAll(".quick-prompt").forEach((button) => {
      button.addEventListener("click", () => {
        if (waitingForApproval || isSubmitting) return;
        input.value = button.dataset.prompt || "";
        autoResizeInput();
        input.focus();
      });
    });

    checkHealth();
  </script>
</body>
</html>
"""


# =============================================================================
# HEALTH CHECK ENDPOINT
# =============================================================================

@app.get("/health")
def health():
    return {"ok": True}


# =============================================================================
# CHAT ENDPOINT
# =============================================================================

@app.post("/chat")
def chat(body: ChatIn):
    config = get_trace_config(body.thread_id)

    out = graph.invoke(
        {"messages": [HumanMessage(content=body.message)]},
        config,
    )
    flush_langfuse(langfuse_client)

    reply = content_to_text(out["messages"][-1].content)

    return format_response(reply, out.get("pending_action"))


# =============================================================================
# HUMAN APPROVAL ENDPOINT
# =============================================================================

@app.post("/approve")
def approve(body: ApproveIn):
    config = get_trace_config(body.thread_id)

    if not body.approve:
        state = graph.get_state(config)
        pending_action = state.values.get("pending_action")

        if pending_action:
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

        return format_response("Action rejected. Nothing was executed.")

    graph.update_state(
        config,
        {"approved": True},
        as_node="agent",
    )

    out = graph.invoke(None, config)
    flush_langfuse(langfuse_client)

    reply = content_to_text(out["messages"][-1].content)

    return format_response(reply, out.get("pending_action"))
