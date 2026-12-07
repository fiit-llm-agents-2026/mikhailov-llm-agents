import asyncio
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatType
from aiogram.types import Message
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)


class TelegramChat:
    def __init__(self, client: httpx.AsyncClient, username: str):
        self._client = client
        self._username = username
        self._evidence = Path(
            os.getenv("TELEGRAM_EVIDENCE_PATH", "runs/telegram-session-08.jsonl")
        )

    async def reply(self, message: Message):
        if message.chat.type != ChatType.PRIVATE:
            await message.answer(
                "Для отдельной истории и памяти напишите мне в личный чат."
            )
            return
        text = message.text or ""
        if text.split(maxsplit=1)[0].split("@")[0] == "/start":
            await message.answer(
                "Помогу подобрать продукты по учебному каталогу. "
                "Запись в память требует /approve или /reject. "
                "Исправить запись: /edit новый текст."
            )
            return
        payload = {"user_id": f"tg-{message.chat.id}", "source": "telegram"}
        command = text.split(maxsplit=1)[0].split("@")[0]
        if command in {"/approve", "/reject"}:
            payload["decision"] = command[1:]
        elif command == "/edit":
            parts = text.split(maxsplit=1)
            if len(parts) < 2:
                await message.answer("Используйте /edit новый текст для памяти.")
                return
            payload.update(decision="edit", edited_text=parts[1])
        else:
            payload["message"] = text

        events = []
        try:
            async with self._client.stream(
                "POST", f"/chat/{message.chat.id}", json=payload
            ) as response:
                response.raise_for_status()
                completed = False
                async for line in response.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    data = line[6:]
                    if data == "[DONE]":
                        completed = True
                    else:
                        events.append(json.loads(data))
                if any(event["type"] == "error" for event in events):
                    await message.answer(
                        next(e["message"] for e in events if e["type"] == "error")
                    )
                    return
                if not completed:
                    raise RuntimeError("API stream ended without completion")
        except httpx.HTTPError, ValueError, RuntimeError:
            logger.warning("API request failed for telegram chat %s", message.chat.id)
            await message.answer(
                "API сейчас недоступен или ход прерван. Попробуйте снова после запуска API."
            )
            return

        answer = "".join(event["text"] for event in events if event["type"] == "text")
        for event in events:
            if event["type"] == "approval":
                answer += (
                    "\nПодтвердите запись: /approve, /reject или /edit новый текст.\n"
                )
                answer += json.dumps(
                    event["request"]["action_requests"], ensure_ascii=False
                )
        answer = answer.strip() or "Ход завершён."
        for start in range(0, len(answer), 4000):
            await message.answer(answer[start : start + 4000])
        self._evidence.parent.mkdir(parents=True, exist_ok=True)
        with self._evidence.open("a") as file:
            file.write(
                json.dumps(
                    {
                        "time": datetime.now(UTC).isoformat(),
                        "bot": self._username,
                        "chat_id": message.chat.id,
                        "update_message_id": message.message_id,
                        "request": payload,
                        "answer": answer,
                        "events": events,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        logger.info("telegram turn delivered: chat=%s", message.chat.id)


async def run():
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    bot = Bot(os.environ["TELEGRAM_BOT_TOKEN"])
    try:
        identity = await bot.get_me()
        logger.info("Starting @%s", identity.username)
        async with httpx.AsyncClient(
            base_url=os.getenv("AGENT_API_URL", "http://localhost:8000"),
            timeout=httpx.Timeout(300, connect=10),
        ) as client:
            chat = TelegramChat(client, identity.username)
            dispatcher = Dispatcher()
            dispatcher.message.register(chat.reply, F.text)
            await dispatcher.start_polling(bot, handle_as_tasks=False)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run())
