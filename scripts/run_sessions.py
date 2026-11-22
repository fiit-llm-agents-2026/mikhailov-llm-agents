import argparse
import contextlib
import io
import json
import os
import time
from pathlib import Path
from uuid import uuid4

from langfuse import get_client
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.store.sqlite import SqliteStore

from agent import SYSTEM, ask, build_agent, memory_middlewares
from observability import PROMPT_LABEL, PROMPT_NAME, trace_config


def redact(value):
    secrets = [
        secret
        for key, secret in os.environ.items()
        if secret
        and any(part in key for part in ("KEY", "TOKEN", "PASSWORD", "SECRET"))
    ]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "REDACTED")
        return value
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    return value


def export_trace(
    client, trace_id: str, destination: Path, *, generations: int = 1
) -> dict:
    trace = None
    complete = False
    for _ in range(20):
        try:
            trace = client.api.trace.get(trace_id).model_dump(
                mode="json", by_alias=True
            )
        except Exception as error:
            if getattr(error, "status_code", None) != 404:
                raise
        if trace:
            observations = trace["observations"]
            complete = any(
                item["name"] == "food-agent-turn" and item.get("endTime")
                for item in observations
            )
            if (
                complete
                and sum(item["type"] == "GENERATION" for item in observations)
                >= generations
            ):
                break
        time.sleep(2)
    if (
        not trace
        or not complete
        or sum(item["type"] == "GENERATION" for item in trace["observations"])
        < generations
    ):
        raise RuntimeError(f"trace {trace_id} was not ingested")
    cleaned = redact(trace)
    destination.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n")
    return cleaned


def run_sessions(output: Path | None = None) -> None:
    client = get_client()
    if not client.auth_check():
        raise RuntimeError("local Langfuse rejected the configured keys")
    prompt = client.create_prompt(
        name=PROMPT_NAME,
        prompt=SYSTEM,
        labels=[PROMPT_LABEL],
        tags=["food-agent", "session-07"],
        commit_message="add food agent prompt for session 07",
    )
    prompt = client.get_prompt(PROMPT_NAME, label=PROMPT_LABEL, cache_ttl_seconds=0)
    user_id = f"profitist-demo-{uuid4().hex[:8]}"
    if output is None:
        output = Path("runs/traces") / user_id
    output.mkdir(parents=True, exist_ok=True)
    evidence = {
        "user_id": user_id,
        "prompt": {
            "name": prompt.name,
            "label": PROMPT_LABEL,
            "version": prompt.version,
        },
    }
    with (
        SqliteSaver.from_conn_string("session-06-07.db") as saver,
        SqliteStore.from_conn_string("session-06-07.db") as store,
    ):
        graph = build_agent(
            saver, memory_middlewares("summary"), store, system_prompt=prompt.compile()
        )
        config = trace_config(user_id, "session-06", prompt=prompt)
        pauses = []

        def reject(payload):
            snapshot = graph.get_state(config)
            pauses.append(
                {
                    "checkpoint_id": snapshot.config["configurable"]["checkpoint_id"],
                    "request": payload,
                }
            )
            print("[человек] ОТКЛОНИТЬ запись. Не повторять.")
            return [
                {"type": "reject", "message": "Не сохранять. Не повторять вызов."}
                for _ in payload["action_requests"]
            ]

        def approve(payload):
            print("[человек] ОДОБРИТЬ запись.")
            return [{"type": "approve"} for _ in payload["action_requests"]]

        question = "Это вымышленный учебный профиль. Запомни через save_memory: предпочитаю гречку на завтрак."
        refused_log = io.StringIO()
        with contextlib.redirect_stdout(refused_log):
            refused = ask(
                graph, "session-06", question, user_id, reviewer=reject, prompt=prompt
            )
        if not pauses:
            raise RuntimeError("model did not request a memory write")
        after_reject = len(store.search((user_id, "memories")))
        if after_reject:
            raise AssertionError("rejected write reached the store")
        refused_checkpoint = graph.get_state(config).config["configurable"][
            "checkpoint_id"
        ]
        approved_log = io.StringIO()
        with contextlib.redirect_stdout(approved_log):
            approved = ask(
                graph,
                "session-06",
                None,
                user_id,
                checkpoint_id=pauses[0]["checkpoint_id"],
                reviewer=approve,
                prompt=prompt,
            )
        memories = [hit.value for hit in store.search((user_id, "memories"))]
        if len(memories) != 1:
            raise AssertionError(f"expected one approved memory, got {len(memories)}")
        evidence["session06"] = {
            "question": question,
            "pauses": pauses,
            "refused_transcript": refused_log.getvalue(),
            "approved_transcript": approved_log.getvalue(),
            "memories_after_reject": after_reject,
            "memories_after_approve": memories,
            "refused_checkpoint": refused_checkpoint,
            "approved_checkpoint": graph.get_state(config).config["configurable"][
                "checkpoint_id"
            ],
            "refused_messages": [
                m.model_dump(mode="json") for m in refused["messages"]
            ],
            "approved_messages": [
                m.model_dump(mode="json") for m in approved["messages"]
            ],
            "refused_traces": refused["trace_ids"],
            "approved_traces": approved["trace_ids"],
        }
        print("session 06: reject, fork and approve verified", flush=True)
        question = (
            "Для вымышленного учебного примера вызови food_search с gluten_free=true и lactose_free=true. "
            "Затем отдельными вызовами food_check проверь buckwheat и milk. "
            "Сравни результаты по данным каталога кратко, без медицинских советов. Ничего не сохраняй в память."
        )
        dialogue = []
        questions = [
            question,
            "Проверь теперь quinoa через food_check и сравни с результатом buckwheat из прошлого ответа.",
        ]
        for question in questions:
            transcript = io.StringIO()
            with contextlib.redirect_stdout(transcript):
                result = ask(graph, "session-07", question, user_id, prompt=prompt)
            dialogue.append(
                {
                    "question": question,
                    "transcript": transcript.getvalue(),
                    "trace_ids": result["trace_ids"],
                }
            )
        tools = [
            call["name"]
            for message in result["messages"]
            for call in getattr(message, "tool_calls", [])
        ]
        if "food_search" not in tools or tools.count("food_check") < 3:
            raise AssertionError(f"missing required tools: {tools}")
        evidence["session07"] = {"dialogue": dialogue, "tools": tools}
        print("session 07: multi-tool dialogue verified", flush=True)
    client.flush()
    (output / "session-06-07-verification.json").write_text(
        json.dumps(redact(evidence), ensure_ascii=False, indent=2) + "\n"
    )
    for label, trace_id in [
        ("06-approved", approved["trace_ids"][-1]),
        ("06-refused", refused["trace_ids"][-1]),
        *[
            (f"07-turn-{index}", turn["trace_ids"][-1])
            for index, turn in enumerate(dialogue, 1)
        ],
    ]:
        trace = export_trace(
            client,
            trace_id,
            output / f"trace-session-{label}.json",
            generations=2 if label.startswith("07") else 1,
        )
        if trace.get("userId") != "profitist":
            raise AssertionError(f"trace {trace_id} is not attributed to profitist")
        print("exported", label, len(trace["observations"]), "observations", flush=True)
    print("Saved", output / "session-06-07-verification.json", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh-traces", action="store_true")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.refresh_traces:
        output = args.output_dir or Path("runs/traces")
        for path in sorted(output.glob("trace-session-0[67]-*.json")):
            trace_id = json.loads(path.read_text())["id"]
            trace = export_trace(
                get_client(),
                trace_id,
                path,
                generations=2 if "07-turn" in path.name else 1,
            )
            print(path.name, len(trace["observations"]), "observations")
    else:
        run_sessions(args.output_dir)
