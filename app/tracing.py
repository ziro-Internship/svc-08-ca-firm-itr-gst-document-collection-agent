"""Optional Langfuse tracing integration."""

import logging
import os

logger = logging.getLogger(__name__)


def create_langfuse_callback():
    """Create a Langfuse callback when credentials are configured."""

    public_key = os.getenv("LANGFUSE_PUBLIC_KEY")
    secret_key = os.getenv("LANGFUSE_SECRET_KEY")
    base_url = os.getenv("LANGFUSE_BASE_URL")

    if not all([public_key, secret_key, base_url]):
        return None, None

    try:
        from langfuse import get_client
        from langfuse.langchain import CallbackHandler

        client = get_client()
        handler = CallbackHandler()

        return handler, client

    except Exception:
        logger.exception("Langfuse initialization failed.")
        return None, None


def flush_langfuse(client):
    """Flush pending trace events without interrupting the agent."""

    if client is None:
        return

    try:
        client.flush()
    except Exception:
        logger.exception("Failed to flush Langfuse events.")