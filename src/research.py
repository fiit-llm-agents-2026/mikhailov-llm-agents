import operator
import re
from typing import Annotated, Literal, TypedDict

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt
from pydantic import BaseModel, Field

TOPIC = "Как агенту каталога подбирать продукты без глютена, когда карточки неполны?"
FEEDBACK = "Добавь отдельного аналитика по проверке качества ответов агента."

CORPUS = {
    "D1": "Каталог. Карточка киноа содержит явную маркировку «без глютена».",
    "D2": "Каталог. В карточке пшеничного хлеба указана пшеничная мука.",
    "D3": "Пропуск. У рисовых хлебцев в каталоге поле о глютене пустое.",
    "D4": "Маркировка. У овсяных хлопьев есть предупреждение о возможных следах пшеницы.",
    "D5": "Фильтр. Поиск возвращает только карточки с явной подходящей маркировкой.",
    "D6": "Память. Ограничение из профиля применяется к поиску, текущая поправка пользователя приоритетна.",
    "D7": "Проверка. В учебных тестах сверяют каждую рекомендацию с карточкой и отдельно проверяют пустые поля.",
}
_SEARCH_KEYS = ("каталог", "пропуск", "маркировка", "фильтр", "память", "проверка")


class Analyst(BaseModel):
    name: str
    role: str


class Perspectives(BaseModel):
    analysts: list[Analyst] = Field(min_length=3, max_length=5)


class AnalystState(TypedDict):
    name: str
    role: str


class InterviewState(TypedDict):
    interview_topic: str
    analyst: AnalystState
    transcript: Annotated[list[str], operator.add]
    evidence: Annotated[list[str], operator.add]
    sections: Annotated[list[str], operator.add]


class ResearchState(TypedDict):
    topic: str
    feedback: str
    analysts: list[AnalystState]
    sections: Annotated[list[str], operator.add]
    report: str


def stub_search(question: str) -> list[str]:
    words = set(re.findall(r"\w+", question.casefold()))
    return [
        f"[{doc_id}] {body}"
        for doc_id, body in CORPUS.items()
        if body.split(".", 1)[0].casefold() in words
    ]


class ResearchAgent:
    def __init__(self, strong: BaseChatModel, cheap: BaseChatModel):
        self._strong = strong
        self._cheap = cheap
        self._planner = strong.with_structured_output(Perspectives)

    def compile(self):
        interview = StateGraph(InterviewState)
        interview.add_node("ask", self._ask)
        interview.add_node("search", self._search)
        interview.add_node("answer", self._answer)
        interview.add_node("section", self._section)
        interview.add_edge(START, "ask")
        interview.add_edge("ask", "search")
        interview.add_edge("search", "answer")
        interview.add_conditional_edges("answer", self._after_answer)
        interview.add_edge("section", END)

        research = StateGraph(ResearchState)
        research.add_node("plan", self._plan)
        research.add_node("review", self._review)
        research.add_node("interview", interview.compile())
        research.add_node("report", self._report)
        research.add_edge(START, "plan")
        research.add_edge("plan", "review")
        research.add_conditional_edges(
            "review", self._after_review, ["plan", "interview"]
        )
        research.add_edge("interview", "report")
        research.add_edge("report", END)
        return research.compile(checkpointer=InMemorySaver())

    def write_solo(self, topic: str, config) -> str:
        sources = "\n".join(f"[{doc_id}] {body}" for doc_id, body in CORPUS.items())
        return self._strong.invoke(self._report_prompt(topic, sources), config).text

    def _plan(self, state: ResearchState) -> dict:
        previous = state.get("analysts", [])
        feedback = state.get("feedback", "")
        instructions = (
            f"Примени поправку редактора: {feedback}. Верни полный обновлённый состав. "
            "Если добавление превышает лимит в пять человек, замени наименее подходящую роль."
            if feedback
            else "Предложи ровно трёх аналитиков с разными ролями."
        )
        team = self._planner.invoke(
            f"План исследования. {instructions}\n"
            f"Тема: {state['topic']}\n"
            f"Текущая команда: {previous}"
        )
        if team is None:
            raise ValueError(
                "План исследования: модель не вернула структурированный состав"
            )
        if not previous and len(team.analysts) != 3:
            raise ValueError(
                "Первый план исследования должен содержать трёх аналитиков"
            )
        if len({analyst.name for analyst in team.analysts}) != len(team.analysts):
            raise ValueError(
                "План исследования: названия аналитиков должны быть уникальными"
            )
        return {"analysts": [analyst.model_dump() for analyst in team.analysts]}

    def _review(self, state: ResearchState) -> dict:
        decision = interrupt(state["analysts"])
        return {"feedback": decision.strip()}

    def _after_review(self, state: ResearchState) -> str | list[Send]:
        if state["feedback"].casefold() == "approve":
            return [
                Send(
                    "interview",
                    {
                        "interview_topic": state["topic"],
                        "analyst": analyst,
                        "transcript": [],
                        "evidence": [],
                        "sections": [],
                    },
                )
                for analyst in state["analysts"]
            ]
        return "plan"

    def _ask(self, state: InterviewState) -> dict:
        analyst = state["analyst"]
        prompt = (
            f"Вопрос аналитика. Ты {analyst['name']}, роль: {analyst['role']}. "
            f"Тема: {state['interview_topic']}\n"
            f"Интервью до этого: {state['transcript']}\n"
            "Задай один новый вопрос и включи в него одно или два ключевых слова "
            f"точно в указанной форме: {', '.join(_SEARCH_KEYS)}."
        )
        return {"transcript": [self._interview_reply(state, prompt)]}

    def _search(self, state: InterviewState) -> dict:
        return {"evidence": stub_search(state["transcript"][-1])}

    def _answer(self, state: InterviewState) -> dict:
        sources = "\n".join(dict.fromkeys(state["evidence"]))
        prompt = (
            f"Ответ эксперта. Вопрос: {state['transcript'][-1]}\n"
            "Ответь кратко по найденным карточкам, сохрани ссылки [D1] и т. п. "
            f"Если данных мало, скажи об этом.\nКарточки:\n{sources}"
        )
        return {"transcript": [self._interview_reply(state, prompt)]}

    def _after_answer(self, state: InterviewState) -> Literal["ask", "section"]:
        return "section" if len(state["transcript"]) >= 4 else "ask"

    def _section(self, state: InterviewState) -> dict:
        sources = "\n".join(dict.fromkeys(state["evidence"]))
        prompt = (
            "Раздел интервью. Сформулируй один вывод с его ограничениями. "
            "Используй только факты из найденных карточек, сохрани ссылки на них. "
            "Вопросы аналитика содержат гипотезы. Не переноси гипотезы в вывод.\n"
            f"Интервью: {state['transcript']}\nКарточки:\n{sources}"
        )
        reply = self._interview_reply(state, prompt)
        return {"sections": [f"{state['analyst']['name']}: {reply}"]}

    def _interview_reply(self, state: InterviewState, prompt: str) -> str:
        return self._cheap.invoke(
            prompt, {"metadata": {"analyst": state["analyst"]["name"]}}
        ).text

    def _report(self, state: ResearchState) -> dict:
        sections = "\n\n".join(state["sections"])
        return {
            "report": self._strong.invoke(
                self._report_prompt(state["topic"], sections)
            ).text
        }

    @staticmethod
    def _report_prompt(topic: str, materials: str) -> str:
        return (
            f"Итоговый отчёт. Тема: {topic}\n"
            "Напиши по-русски до 160 слов. Опиши правила агента, пограничный случай "
            "и способ проверки. Сохрани ссылки на карточки в формате [D1]. "
            f"Включай только утверждения, подтверждённые материалами.\n\n{materials}"
        )
