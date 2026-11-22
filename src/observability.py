from langfuse.langchain import CallbackHandler

PROMPT_NAME = "food-agent-system"
PROMPT_LABEL = "session-07"


def trace_config(user_id: str, thread_id: str, *, prompt=None) -> dict:
    session_id = f"{user_id}:{thread_id}"
    metadata = {
        "langfuse_session_id": session_id,
        "langfuse_user_id": "profitist",
        "langfuse_tags": ["food-agent", "session-06", "session-07"],
    }
    if prompt is not None:
        metadata["langfuse_prompt"] = prompt
    return {
        "configurable": {"thread_id": session_id},
        "recursion_limit": 12,
        "callbacks": [CallbackHandler()],
        "metadata": metadata,
    }
