import json
import os
from contextlib import asynccontextmanager, closing
from typing import Annotated

import anyio
from fastapi import FastAPI, Path
from fastapi.responses import StreamingResponse

from chat_schema import ChatRequest
from chat_service import open_chat_service


def create_app(service_factory=open_chat_service) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        with service_factory(os.environ["AGENT_DATABASE_URL"]) as service:
            app.state.chat = service
            yield

    app = FastAPI(title="Food agent", lifespan=lifespan)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/chat/{thread_id}")
    def chat(
        thread_id: Annotated[
            str, Path(min_length=1, max_length=100, pattern=r"^[\w-]+$")
        ],
        request: ChatRequest,
    ):
        async def events():
            send, receive = anyio.create_memory_object_stream(16)

            def produce():
                with closing(app.state.chat.stream(thread_id, request)) as stream:
                    try:
                        for event in stream:
                            anyio.from_thread.run(send.send, event)
                    finally:
                        anyio.from_thread.run(send.aclose)

            async with anyio.create_task_group() as tasks:
                tasks.start_soon(anyio.to_thread.run_sync, produce)
                async with receive:
                    async for event in receive:
                        data = (
                            "[DONE]"
                            if event["type"] == "done"
                            else json.dumps(event, ensure_ascii=False)
                        )
                        yield f"data: {data}\n\n"

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


app = create_app()
