import logging
from contextlib import contextmanager
from threading import Lock

from langfuse import get_client
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.store.postgres import PostgresStore
from langgraph.types import Command
from trustcall import create_extractor

from agent import (
    UserContext,
    build_agent,
    chat_model,
    memory_middlewares,
    process_extractor,
)
from chat_schema import ChatRequest
from memory import Profile as ProfileSchema
from observability import PROMPT_LABEL, PROMPT_NAME, trace_config

logger = logging.getLogger(__name__)


class TurnConflict(ValueError):
    pass


class ChatService:
    def __init__(self, graph, store, *, extractor=None, prompt=None):
        self._graph = graph
        self._store = store
        self._extractor = extractor
        self._prompt = prompt
        self._lock = Lock()

    def stream(self, thread_id: str, request: ChatRequest):
        config = trace_config(request.user_id, thread_id, prompt=self._prompt)
        config["metadata"]["langfuse_tags"] = [
            "food-agent",
            "session-08",
            request.source,
        ]
        profile_text = request.message
        client = get_client()
        with self._lock:
            try:
                snapshot = self._graph.get_state(config)
                pending = [item for task in snapshot.tasks for item in task.interrupts]
                if request.message is not None:
                    if pending:
                        raise TurnConflict("сначала подтвердите или отклоните запись")
                    incoming = {
                        "messages": [{"role": "user", "content": request.message}]
                    }
                else:
                    if not pending:
                        raise TurnConflict("нет записи, ожидающей согласования")
                    responses = {}
                    approved = []
                    for item in pending:
                        decisions = []
                        for action in item.value["action_requests"]:
                            decision = {"type": request.decision}
                            if request.decision == "reject":
                                decision["message"] = "Не сохраняй и не повторяй вызов."
                            elif request.decision == "edit":
                                arguments = {
                                    **action["args"],
                                    "text": request.edited_text,
                                }
                                decision["edited_action"] = {
                                    "name": action["name"],
                                    "args": arguments,
                                }
                                approved.append(request.edited_text)
                            else:
                                approved.append(action["args"]["text"])
                            decisions.append(decision)
                        responses[item.id] = {"decisions": decisions}
                    incoming = Command(resume=responses)
                    profile_text = "\n".join(approved)

                interrupts = []
                with client.start_as_current_observation(
                    name="food-agent-turn"
                ) as span:
                    for mode, chunk in self._graph.stream(
                        incoming,
                        config,
                        context=UserContext(request.user_id),
                        stream_mode=["messages", "updates"],
                    ):
                        if mode == "messages":
                            message, metadata = chunk
                            if (
                                metadata.get("langgraph_node") == "model"
                                and message.text
                            ):
                                yield {"type": "text", "text": message.text}
                        else:
                            interrupts.extend(chunk.get("__interrupt__", ()))
                    if interrupts:
                        for item in interrupts:
                            yield {"type": "approval", "request": item.value}
                    elif profile_text and self._extractor is not None:
                        process_extractor(
                            self._extractor,
                            profile_text,
                            request.user_id,
                            self._store,
                            config=config,
                        )
                    trace_id = span.trace_id
                client.flush()
                yield {
                    "type": "trace",
                    "trace_id": trace_id,
                    "paused": bool(interrupts),
                }
                yield {"type": "done"}
            except TurnConflict as error:
                yield {"type": "error", "message": str(error)}
            except Exception:
                logger.exception("chat turn failed for thread %s", thread_id)
                yield {
                    "type": "error",
                    "message": "Ход не завершён. Проверьте журналы API.",
                }
            finally:
                client.flush()


@contextmanager
def open_chat_service(database_url: str):
    client = get_client()
    with (
        PostgresSaver.from_conn_string(database_url) as saver,
        PostgresStore.from_conn_string(database_url) as store,
    ):
        saver.setup()
        store.setup()
        logger.info("Postgres checkpoint and memory schemas are ready")
        prompt = client.get_prompt(PROMPT_NAME, label=PROMPT_LABEL)
        graph = build_agent(
            saver, memory_middlewares("summary"), store, system_prompt=prompt.compile()
        )
        extractor = create_extractor(
            chat_model("cheap"), tools=[ProfileSchema], tool_choice="Profile"
        )
        try:
            yield ChatService(graph, store, extractor=extractor, prompt=prompt)
        finally:
            client.flush()
