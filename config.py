import os
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()

class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "prod-secure-token-change-me")
    DEBUG = os.environ.get("DEBUG", "False").lower() == "true"
    PORT = int(os.environ.get("PORT", 5000))
    BASE_URL = os.environ.get("BASE_URL", "http://localhost:5000").rstrip("/")

    DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///real_estate.db")
    DISPLAY_TIMEZONE = os.environ.get("DISPLAY_TIMEZONE", "Europe/Moscow")

    EXOLVE_API_KEY = os.environ.get("EXOLVE_API_KEY", "")
    EXOLVE_NUMBER = os.environ.get("EXOLVE_NUMBER", "")
    EXOLVE_CALLBACK_RESOURCE_ID = os.environ.get("EXOLVE_CALLBACK_RESOURCE_ID", "")

    EXOLVE_CAMPAIGN_ID = os.environ.get("EXOLVE_CAMPAIGN_ID", "")
    EXOLVE_CAMPAIGN_URL = os.environ.get(
        "EXOLVE_CAMPAIGN_URL",
        "https://api.exolve.ru/campaign/v1/Call"
    )

    UNISENDER_API_KEY = os.environ.get("UNISENDER_API_KEY", "")
    UNISENDER_LIST_ID = os.environ.get("UNISENDER_LIST_ID", "1")
    EMAIL_FROM = os.environ.get("EMAIL_FROM", "info@yourdomain.com")
    EMAIL_UNSUBSCRIBE_URL = os.environ.get(
        "EMAIL_UNSUBSCRIBE_URL",
        f"{BASE_URL}/unsubscribe"
    )

    SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.yandex.ru")
    SMTP_PORT = int(os.environ.get("SMTP_PORT", 465))
    SMTP_USER = os.environ.get("SMTP_USER", "")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")

    @classmethod
    def validate_required_settings(cls) -> None:
        """Проверяет обязательные переменные окружения."""
        required = [
            "BASE_URL", "EXOLVE_API_KEY", "EXOLVE_NUMBER",
            "EXOLVE_CALLBACK_RESOURCE_ID", "EXOLVE_CAMPAIGN_ID",
            "EXOLVE_CAMPAIGN_URL", "EMAIL_FROM",
        ]

        missing_or_placeholder = []
        for key in required:
            value = str(getattr(cls, key, "") or "").strip()
            if not value or value.startswith("your_") or "your-domain" in value or "yourdomain" in value or "example.com" in value:
                missing_or_placeholder.append(key)

        if missing_or_placeholder:
            raise RuntimeError("Заполните .env: " + ", ".join(missing_or_placeholder))

        if not cls.EXOLVE_NUMBER.isdigit():
            raise RuntimeError("EXOLVE_NUMBER должен содержать только цифры.")

        if not cls.EXOLVE_CALLBACK_RESOURCE_ID.isdigit():
            raise RuntimeError("EXOLVE_CALLBACK_RESOURCE_ID должен быть числом.")

        try:
            ZoneInfo(cls.DISPLAY_TIMEZONE)
        except Exception as e:
            raise RuntimeError(f"Некорректный DISPLAY_TIMEZONE={cls.DISPLAY_TIMEZONE}") from e