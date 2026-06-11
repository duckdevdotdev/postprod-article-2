import logging
import requests
from config import Config

logger = logging.getLogger("ExolveClient")


class ExolveClient:
    """Клиент для API Exolve (Callback, Campaign, SMS)."""

    def __init__(self, api_key: str, exolve_number: str):
        self.api_key = api_key
        self.exolve_number = exolve_number
        self.base_url = "https://api.exolve.ru"
        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }

    def initiate_callback(self, operator_phone: str, client_phone: str, request_description: str,
                          callback_resource_id: str) -> str:
        """Запускает Callback. line_1 — риелтор, line_2 — клиент."""
        url = f"{self.base_url}/call/v1/MakeCallback"

        # При необходимости TTS можно заменить на заранее загруженный аудиофайл.
        payload = {
            "request_description": request_description,
            "number_code": int(self.exolve_number),
            "callback_resource_id": int(callback_resource_id),
            "duration": 1800,
            "line_1": {
                "destinations": [{"number": operator_phone, "timeout": 30}],
                "ring_logic": 1,
                "audio": {"tts": {"text": "Заявка с сайта. Соединяем с клиентом.", "voice": 1, "lang": 1}}
            },
            "line_2": {
                "destinations": [{"number": client_phone, "timeout": 30}],
                "ring_logic": 1,
                "audio": {"tts": {"text": "Здравствуйте. Соединяем вас с риелтором.", "voice": 1, "lang": 1}}
            }
        }

        response = requests.post(url, json=payload, headers=self.headers, timeout=15)
        response.raise_for_status()

        call_id = response.json().get("call_id")
        if not call_id:
            raise RuntimeError(f"No call_id returned. Response: {response.text}")

        logger.info("Callback отправлен. call_id=%s", call_id)
        return str(call_id)

    def start_robo_call(self, client_phone: str, deal_id: int, object_id: int) -> str:
        """Запускает голосовую кампанию (опрос)."""
        payload = {
            "campaign_id": Config.EXOLVE_CAMPAIGN_ID,
            "params": {
                "destination": client_phone,
                "initialData": {
                    "deal_id": str(deal_id),
                    "object_id": str(object_id),
                    "scenario": "renter_real_estate"
                }
            }
        }

        response = requests.post(Config.EXOLVE_CAMPAIGN_URL, json=payload, headers=self.headers, timeout=20)
        response.raise_for_status()

        result = response.json()
        call_id = result.get("call_id") or result.get("id")
        if not call_id:
            raise RuntimeError(f"No call_id returned. Response: {response.text}")

        logger.info("Робот запущен. deal_id=%s, call_id=%s", deal_id, call_id)
        return str(call_id)

    def send_sms(self, destination: str, text: str) -> str:
        """Отправляет SMS (возвращает message_id)."""
        url = f"{self.base_url}/messaging/v1/SendSMS"
        payload = {"number": self.exolve_number, "destination": destination, "text": text}

        response = requests.post(url, json=payload, headers=self.headers, timeout=10)
        response.raise_for_status()

        result = response.json()
        message_id = result.get("message_id") or result.get("id")
        if not message_id:
            raise RuntimeError(f"No message_id returned. Response: {response.text}")

        logger.info("SMS отправлено. message_id=%s", message_id)
        return str(message_id)