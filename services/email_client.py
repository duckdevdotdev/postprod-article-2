import html
import logging
import smtplib
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo
import requests
from config import Config

logger = logging.getLogger("EmailClient")


def _ensure_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _format_slot(value: datetime) -> str:
    display_tz = ZoneInfo(Config.DISPLAY_TIMEZONE)
    return _ensure_aware_utc(value).astimezone(display_tz).strftime("%d.%m в %H:%M")


class EmailClient:
    """Отправка писем риелторам."""

    @staticmethod
    def send_realtor_card(realtor_email: str, deal_id: int, object_address: str, price: int, client_phone: str, answers: dict, slots: list[datetime], action_links: dict) -> bool:
        """Формирует и отправляет карточку заявки риелтору."""
        safe_address = html.escape(object_address)
        safe_phone = html.escape(client_phone)
        safe_who = html.escape(answers.get("who_will_live") or "Не указано")
        safe_pets = html.escape(answers.get("has_pets") or "Не указано")
        safe_ready = html.escape(answers.get("ready_to_move") or "Не указано")
        safe_time = html.escape(answers.get("convenient_view_time") or "Не указано")

        slot_1_str = _format_slot(slots[0])
        slot_2_str = _format_slot(slots[1])

        html_body = f"""
        <html>
        <body style="font-family: Arial, sans-serif; line-height: 1.6; max-width: 600px; margin: auto; padding: 20px;">
            <h2>Заявка на аренду (ID: {deal_id})</h2>
            <p><strong>Адрес:</strong> {safe_address}</p>
            <p><strong>Стоимость:</strong> {price} руб./мес.</p>
            <p><strong>Телефон клиента:</strong> {safe_phone}</p>
            <h3>Анкета робота:</h3>
            <p>Кто будет жить: {safe_who}<br>Питомцы: {safe_pets}<br>Заезд: {safe_ready}<br>Время: {safe_time}</p>
            <h3>Действия:</h3>
            <div style="display: flex; gap: 10px; margin-top: 15px; flex-wrap: wrap;">
                <a href="{action_links['slot_1']}" style="background: #27ae60; color: white; padding: 12px; text-decoration: none; border-radius: 4px;">Показ {slot_1_str}</a>
                <a href="{action_links['slot_2']}" style="background: #2980b9; color: white; padding: 12px; text-decoration: none; border-radius: 4px;">Показ {slot_2_str}</a>
                <a href="{action_links['call']}" style="background: #f39c12; color: white; padding: 12px; text-decoration: none; border-radius: 4px;">Позвонить клиенту</a>
                <a href="{action_links['clarify']}" style="background: #7f8c8d; color: white; padding: 12px; text-decoration: none; border-radius: 4px;">Уточнить</a>
            </div>
        </body>
        </html>
        """

        if Config.UNISENDER_API_KEY:
            return EmailClient._send_via_unisender(realtor_email, html_body)
        return EmailClient._send_via_smtp(realtor_email, html_body)

    @staticmethod
    def _send_via_unisender(to_email: str, html_body: str) -> bool:
        url = "https://api.unisender.com/ru/api/sendEmail"

        payload = {
            "api_key": Config.UNISENDER_API_KEY,
            "email": to_email,
            "sender_name": "Ассистент Недвижимости",
            "sender_email": Config.EMAIL_FROM,
            "subject": "Результаты анкетирования клиента",
            "body": html_body,
            "list_id": Config.UNISENDER_LIST_ID
        }

        try:
            response = requests.post(url, data=payload, timeout=10)
            response.raise_for_status()

            result = response.json()
            if "error" in result:
                logger.error("Ошибка Unisender: %s", result.get("error"))
                return False

            return True

        except Exception as e:
            logger.error("Ошибка отправки через Unisender: %s", e)
            return False

    @staticmethod
    def _send_via_smtp(to_email: str, html_body: str) -> bool:
        if not Config.SMTP_USER or not Config.SMTP_PASSWORD:
            logger.info("[EMAIL MOCK] To: %s", to_email)
            return True
        msg = MIMEMultipart()
        msg["From"] = Config.EMAIL_FROM
        msg["To"] = to_email
        msg["Subject"] = "Результаты анкетирования клиента"
        msg.attach(MIMEText(html_body, "html"))
        try:
            with smtplib.SMTP_SSL(Config.SMTP_HOST, Config.SMTP_PORT, timeout=10) as server:
                server.login(Config.SMTP_USER, Config.SMTP_PASSWORD)
                server.sendmail(Config.EMAIL_FROM, to_email, msg.as_string())
            return True
        except Exception as e:
            logger.error("Ошибка SMTP: %s", e)
            return False