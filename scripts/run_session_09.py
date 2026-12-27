import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter, sleep
from uuid import uuid4

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.types import Command

from research import FEEDBACK, TOPIC, ResearchAgent


class OfflineResearchModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "session-09-fixture"

    def bind_tools(self, tools, **kwargs):
        return self.bind()

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        sleep(0.03)
        prompt = messages[-1].text
        if prompt.startswith("План исследования."):
            team = [
                {"name": "Редактор каталога", "role": "полнота карточек"},
                {"name": "Специалист по поиску", "role": "фильтрация каталога"},
                {"name": "Редактор профиля", "role": "контекст пользователя"},
            ]
            if FEEDBACK in prompt:
                team.append(
                    {"name": "Специалист по качеству", "role": "проверка ответов"}
                )
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "Perspectives",
                        "args": {"analysts": team},
                        "id": str(uuid4()),
                    }
                ],
            )
        elif prompt.startswith("Вопрос аналитика."):
            keys = {
                "полнота карточек": ("каталог", "маркировка"),
                "фильтрация каталога": ("фильтр", "пропуск"),
                "контекст пользователя": ("память", "фильтр"),
                "проверка ответов": ("проверка", "пропуск"),
            }
            role = next(role for role in keys if role in prompt)
            first_question, follow_up = keys[role]
            key = first_question if "Интервью до этого: []" in prompt else follow_up
            message = AIMessage(content=f"Что известно по ключу «{key}»?")
        elif prompt.startswith(("Ответ эксперта.", "Раздел интервью.")):
            evidence = prompt.partition("Карточки:\n")[2].strip()
            message = AIMessage(
                content=evidence or "В корпусе не найдено подтверждения."
            )
        else:
            message = AIMessage(
                content=(
                    "Применяйте фильтр по явной маркировке [D1][D5]. "
                    "Учитывайте текущую поправку пользователя [D6]. "
                    "Пустое поле и предупреждение о следах требуют отдельной обработки [D3][D4]. "
                    "В тестах сверяйте рекомендации с карточками и проверяйте пропуски [D7]."
                )
            )
        return ChatResult(generations=[ChatGeneration(message=message)])


class ModelTrace(BaseCallbackHandler):
    def __init__(self, *, approximate: bool):
        self._approximate = approximate
        self._origin = perf_counter()
        self._calls = {}

    def on_chat_model_start(
        self, serialized, messages, *, run_id, parent_run_id, metadata, **kwargs
    ):
        self._calls[run_id] = {
            "run_id": str(run_id),
            "parent_run_id": str(parent_run_id) if parent_run_id else None,
            "variant": metadata["variant"],
            "phase": metadata["phase"],
            "node": metadata.get("langgraph_node", "solo"),
            "analyst": metadata.get("analyst"),
            "started_seconds": perf_counter() - self._origin,
        }
        if self._approximate:
            self._calls[run_id]["input_tokens"] = count_tokens_approximately(
                messages[0]
            )

    def on_llm_end(self, response, *, run_id, **kwargs):
        call = self._calls[run_id]
        call["ended_seconds"] = perf_counter() - self._origin
        message = response.generations[0][0].message
        if self._approximate:
            call["output_tokens"] = count_tokens_approximately([message])
            call["total_tokens"] = call["input_tokens"] + call["output_tokens"]
        else:
            usage = message.usage_metadata or {}
            for field in ("input_tokens", "output_tokens", "total_tokens"):
                call[field] = usage.get(field)
            call["model"] = message.response_metadata.get("model_name")

    def export(self) -> list[dict]:
        return sorted(self._calls.values(), key=lambda call: call["started_seconds"])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    if args.offline:
        strong = cheap = OfflineResearchModel()
    else:
        from agent import chat_model

        strong = chat_model("strong", max_retries=0)
        cheap = chat_model("cheap", max_retries=0)

    agent = ResearchAgent(strong, cheap)
    graph = agent.compile()
    trace = ModelTrace(approximate=args.offline)
    config = {
        "configurable": {"thread_id": uuid4().hex},
        "recursion_limit": 50,
        "callbacks": [trace],
    }
    states = {}
    phases = {
        "plan": {"topic": TOPIC},
        "revise": Command(resume=FEEDBACK),
        "approve": Command(resume="approve"),
    }
    started_at = datetime.now(UTC).isoformat()
    for phase, graph_input in phases.items():
        states[phase] = graph.invoke(
            graph_input, {**config, "metadata": {"variant": "team", "phase": phase}}
        )
    initial = states["plan"]["__interrupt__"][0].value
    revised = states["revise"]["__interrupt__"][0].value
    if initial == revised:
        raise RuntimeError("Состав аналитиков не изменился после поправки редактора")
    result = states["approve"]
    solo = agent.write_solo(
        TOPIC,
        {"callbacks": [trace], "metadata": {"variant": "solo", "phase": "compare"}},
    )

    calls = trace.export()
    interviews = []
    for analyst in revised:
        name = analyst["name"]
        branch = [call for call in calls if call["analyst"] == name]
        if [call["node"] for call in branch] != [
            "ask",
            "answer",
            "ask",
            "answer",
            "section",
        ]:
            raise RuntimeError(f"Неполная трасса интервью аналитика {name}")
        interviews.append(
            {
                "analyst": name,
                "started_seconds": branch[0]["started_seconds"],
                "ended_seconds": branch[-1]["ended_seconds"],
            }
        )
    if (
        len(result["sections"]) != len(revised)
        or {"transcript", "evidence"} & result.keys()
    ):
        raise RuntimeError("Интервью: нарушен контракт слияния разделов")
    if max(span["started_seconds"] for span in interviews) >= min(
        span["ended_seconds"] for span in interviews
    ):
        raise RuntimeError("Интервью: у веток нет общего интервала выполнения")

    export = {
        "topic": TOPIC,
        "started_at_utc": started_at,
        "token_source": "approximate fixture counts"
        if args.offline
        else "provider usage_metadata",
        "feedback": FEEDBACK,
        "initial_analysts": initial,
        "revised_analysts": revised,
        "sections": result["sections"],
        "team_report": result["report"],
        "solo_report": solo,
        "interviews": interviews,
        "model_calls": calls,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(export, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"{len(initial)} → {len(revised)} аналитиков; {len(calls)} вызовов; {args.output}"
    )


if __name__ == "__main__":
    main()
