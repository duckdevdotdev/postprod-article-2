import hashlib
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from flask import Flask, request, jsonify, render_template_string
from sqlalchemy.exc import IntegrityError

from config import Config
from database import (
    SessionLocal, init_db, Deal, RealEstateObject,
    Realtor, ActionToken, ViewingSlot, CallSession,
)
from services.email_client import EmailClient
from services.exolve_client import ExolveClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("RealEstateApp")

app = Flask(__name__)
app.config.from_object(Config)

# Инициализация приложения
Config.validate_required_settings()
init_db()

exolve = ExolveClient(api_key=Config.EXOLVE_API_KEY, exolve_number=Config.EXOLVE_NUMBER)

REALTOR_RESPONSE_HTML = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Статус</title>
<style>body { font-family: Arial; text-align: center; padding: 50px; }</style>
</head><body><h2>{{ message }}</h2></body></html>
"""

REALTOR_CONFIRM_HTML = """
<!DOCTYPE html><html><head><meta charset="utf-8"><title>Подтверждение</title>
<style>body { font-family: Arial; text-align: center; padding: 50px; } button { padding: 10px; cursor: pointer; }</style>
</head><body><h2>Подтвердите действие</h2><p>{{ message }}</p>
<form method="POST" action="/api/v1/realtor/action"><input type="hidden" name="token" value="{{ token }}">
<button type="submit">Подтвердить</button></form></body></html>
"""


def get_json_object():
    data = request.get_json(silent=True)

    if data is None:
        return {}

    if not isinstance(data, dict):
        return None

    return data


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def display_slot(value: datetime) -> str:
    display_tz = ZoneInfo(Config.DISPLAY_TIMEZONE)
    return ensure_aware_utc(value).astimezone(display_tz).strftime("%d.%m в %H:%M")


def normalize_phone(phone: str) -> str | None:
    if not phone: return None
    digits = re.sub(r"\D", "", str(phone))
    if digits.startswith("8") and len(digits) == 11: digits = "7" + digits[1:]
    return digits if len(digits) == 11 and digits.startswith("7") else None


def normalize_object_id(value) -> int | None:
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def check_realtor_availability(db_session, realtor_id: int, target_time: datetime) -> bool:
    """Проверяет, нет ли у риелтора показа в окне ±1 час."""
    target_time = ensure_aware_utc(target_time)
    start_window = target_time - timedelta(hours=1)
    end_window = target_time + timedelta(hours=1)
    conflict = db_session.query(ViewingSlot).filter(
        ViewingSlot.realtor_id == realtor_id,
        ViewingSlot.selected_slot >= start_window,
        ViewingSlot.selected_slot <= end_window,
    ).first()
    return conflict is None


def build_viewing_slots() -> list[datetime]:
    display_tz = ZoneInfo(Config.DISPLAY_TIMEZONE)
    now_local = datetime.now(display_tz)
    slot_1_local = now_local.replace(hour=18, minute=0, second=0, microsecond=0)
    if now_local >= slot_1_local:
        slot_1_local += timedelta(days=1)
    slot_2_local = slot_1_local + timedelta(days=1)
    return [slot_1_local.astimezone(timezone.utc), slot_2_local.astimezone(timezone.utc)]


def generate_action_token(db_session, deal_id: int, action: str, slot_time: datetime | None = None) -> str:
    token = secrets.token_urlsafe(32)
    token_record = ActionToken(
        token=token, deal_id=deal_id, action=action,
        slot_time=ensure_aware_utc(slot_time) if slot_time else None,
        expires_at=utc_now() + timedelta(hours=24),
    )
    db_session.add(token_record)
    return token


def create_realtor_action_links(db_session, deal_id: int, slots: list[datetime]) -> dict:
    base_url = Config.BASE_URL
    t_s1 = generate_action_token(db_session, deal_id, "confirm_slot_1", slot_time=slots[0])
    t_s2 = generate_action_token(db_session, deal_id, "confirm_slot_2", slot_time=slots[1])
    t_call = generate_action_token(db_session, deal_id, "call_client")
    t_clarify = generate_action_token(db_session, deal_id, "clarify")
    return {
        "slot_1": f"{base_url}/api/v1/realtor/action?token={t_s1}",
        "slot_2": f"{base_url}/api/v1/realtor/action?token={t_s2}",
        "call": f"{base_url}/api/v1/realtor/action?token={t_call}",
        "clarify": f"{base_url}/api/v1/realtor/action?token={t_clarify}",
    }


def get_action_description(token_record: ActionToken) -> str:
    if token_record.action in ["confirm_slot_1", "confirm_slot_2"]:
        slot_str = display_slot(token_record.slot_time) if token_record.slot_time else ""
        return f"Подтвердить показ на {slot_str}."
    if token_record.action == "call_client": return "Запустить звонок клиенту."
    if token_record.action == "clarify": return "Отправить заявку в ручное уточнение."
    return "Неизвестное действие."


def invalidate_deal_tokens(db_session, deal_id: int) -> None:
    db_session.query(ActionToken).filter(ActionToken.deal_id == deal_id, ActionToken.is_used.is_(False)).update(
        {"is_used": True})


def is_deal_action_closed(deal: Deal) -> bool:
    return deal.status in ["confirmed", "manual_check"]


def create_call_session(db_session, deal_id: int, local_call_id: str, purpose: str,
                        request_description: str | None = None) -> None:
    session = CallSession(deal_id=deal_id, purpose=purpose, request_description=request_description,
                          local_call_id=str(local_call_id), is_active=True)
    db_session.add(session)


def resolve_deal_from_call_event(db_session, uid: str, payload: dict) -> tuple[Deal | None, bool]:
    """Ищет сделку по идентификатору звонка из webhook."""
    uid = str(uid)
    call_session = db_session.query(CallSession).filter(
        (CallSession.uid == uid) | (CallSession.local_call_id == uid)
    ).first()

    if call_session:
        if not call_session.uid:
            call_session.uid = uid
            db_session.flush()
        deal = db_session.query(Deal).filter_by(id=call_session.deal_id).first()
        if not deal: return None, False

        active_ids = {str(call_session.local_call_id), str(call_session.uid)}
        if deal.exolve_call_id and str(deal.exolve_call_id) not in active_ids:
            return deal, True
        return deal, False

    deal = db_session.query(Deal).filter_by(exolve_call_id=uid).first()
    return deal, False


def _try_backup_or_manual(db_session, deal: Deal):
    real_estate_object = db_session.query(RealEstateObject).filter_by(id=deal.object_id).first()

    if deal.callback_attempt >= 1:
        deal.callback_status = "no_answer"
        deal.status = "manual_check"
        db_session.commit()
        return jsonify({"status": "manual_check"}), 200

    if not real_estate_object or not real_estate_object.backup_realtor:
        deal.callback_status = "no_answer"
        deal.status = "manual_check"
        db_session.commit()
        return jsonify({"status": "manual_check"}), 200

    backup_realtor = real_estate_object.backup_realtor
    try:
        new_call_id = exolve.initiate_callback(
            operator_phone=backup_realtor.phone, client_phone=deal.phone,
            request_description=f"deal_{deal.id}_backup", callback_resource_id=Config.EXOLVE_CALLBACK_RESOURCE_ID,
        )
        deal.exolve_call_id = str(new_call_id)
        deal.realtor_id = backup_realtor.id
        deal.callback_attempt = 1
        deal.callback_status = "requested_backup"
        deal.callback_operator_answered = False
        deal.callback_client_answered = False
        create_call_session(db_session, deal_id=deal.id, local_call_id=str(new_call_id), purpose="backup_callback")
        db_session.commit()
        return jsonify({"status": "backup_started"}), 200
    except Exception as e:
        deal.status = "manual_check"
        db_session.commit()
        return jsonify({"status": "manual_check", "error": str(e)}), 200


@app.route("/api/v1/lead", methods=["POST"])
def receive_lead():
    data = get_json_object()

    if data is None:
        return jsonify({"error": "JSON body must be an object"}), 400

    phone = normalize_phone(data.get("phone"))
    object_id = normalize_object_id(data.get("object_id"))
    deal_type = str(data.get("deal_type") or "").strip().lower()
    source = str(data.get("source") or "").strip() or None

    if not phone or deal_type not in {"renter", "landlord", "sell", "buy"}:
        return jsonify({"error": "Invalid params"}), 400

    idempotency_key = hashlib.md5(
        f"{phone}:{object_id or 'none'}:{deal_type}".encode()
    ).hexdigest()

    db = SessionLocal()
    try:
        existing_deal = db.query(Deal).filter(
            Deal.idempotency_key == idempotency_key,
            Deal.created_at >= utc_now() - timedelta(minutes=15)
        ).first()

        if existing_deal:
            return jsonify({"status": "duplicate"}), 200

        real_estate_object = db.query(RealEstateObject).filter_by(id=object_id).first() if object_id else None

        if not real_estate_object:
            new_deal = Deal(
                phone=phone,
                object_id=object_id,
                deal_type=deal_type,
                source=source,
                status="manual_check",
                idempotency_key=idempotency_key,
            )
            db.add(new_deal)
            db.commit()
            return jsonify({"status": "manual_check", "reason": "object_not_found"}), 200

        realtor = real_estate_object.realtor

        new_deal = Deal(
            phone=phone,
            object_id=real_estate_object.id,
            deal_type=deal_type,
            source=source,
            realtor_id=realtor.id if realtor else None,
            idempotency_key=idempotency_key,
        )
        db.add(new_deal)
        db.commit()

        if deal_type in ["buy", "sell"]:
            if not realtor:
                new_deal.status = "manual_check"
                db.commit()
                return jsonify({"status": "manual_check", "reason": "realtor_not_found"}), 200

            try:
                request_description = f"deal_{new_deal.id}_main"
                call_id = exolve.initiate_callback(
                    operator_phone=realtor.phone,
                    client_phone=phone,
                    request_description=request_description,
                    callback_resource_id=Config.EXOLVE_CALLBACK_RESOURCE_ID,
                )

                new_deal.exolve_call_id = str(call_id)
                new_deal.callback_status = "requested_main"

                create_call_session(
                    db,
                    deal_id=new_deal.id,
                    local_call_id=str(call_id),
                    purpose="main_callback",
                    request_description=request_description,
                )

                db.commit()
                return jsonify({"status": "callback_initiated"}), 200

            except Exception as call_error:
                logger.error("Ошибка запуска callback по сделке %s: %s", new_deal.id, call_error)
                new_deal.status = "manual_check"
                new_deal.callback_status = "failed"
                db.commit()
                return jsonify({"status": "manual_check", "reason": "callback_failed"}), 500

        if deal_type in ["renter", "landlord"]:
            try:
                call_id = exolve.start_robo_call(
                    client_phone=phone,
                    deal_id=new_deal.id,
                    object_id=real_estate_object.id,
                )

                new_deal.exolve_call_id = str(call_id)
                new_deal.robot_status = "started"

                create_call_session(
                    db,
                    deal_id=new_deal.id,
                    local_call_id=str(call_id),
                    purpose="robot_campaign",
                )

                db.commit()
                return jsonify({"status": "robot_calling"}), 200

            except Exception as robot_error:
                logger.error("Ошибка запуска робота по сделке %s: %s", new_deal.id, robot_error)
                new_deal.status = "manual_check"
                new_deal.robot_status = "failed"
                db.commit()
                return jsonify({"status": "manual_check", "reason": "robot_failed"}), 500

        return jsonify({"error": "Unsupported deal type"}), 400

    except Exception as e:
        db.rollback()
        logger.error("Ошибка приёма лида: %s", e)
        return jsonify({"error": "Internal server error"}), 500

    finally:
        db.close()


@app.route("/webhook/voice/call-event", methods=["POST"])
def handle_exolve_call_event():
    data = request.json or {}
    event_type, uid, event_side = data.get("type"), data.get("uid"), data.get("event_side")

    if not uid or event_type not in {"o", "s", "h", "d", "e"}: return jsonify({"status": "ignored"}), 200

    db = SessionLocal()
    try:
        deal, is_stale_event = resolve_deal_from_call_event(db, str(uid), data)
        if is_stale_event or not deal: return jsonify({"status": "ignored"}), 200

        if event_side == "A" and event_type == "s":
            deal.callback_operator_answered = True
            deal.callback_status = "operator_answered"
            db.commit()
            return jsonify({"status": "operator_answered"}), 200

        if event_side == "B" and event_type == "s":
            deal.callback_client_answered = True
            deal.callback_status = "connected"
            deal.status = "completed"
            db.commit()
            return jsonify({"status": "connected"}), 200

        if event_side == "A" and event_type in {"h", "e"}:
            if not deal.callback_operator_answered:
                return _try_backup_or_manual(db, deal)

        if event_side == "A" and event_type == "d":
            if not deal.callback_operator_answered:
                return _try_backup_or_manual(db, deal)

            if not deal.callback_client_answered:
                deal.callback_status = "client_no_answer"
                deal.status = "manual_check"
                db.commit()
                return jsonify({"status": "client_no_answer"}), 200

            deal.callback_status = "connected"
            deal.status = "completed"
            db.commit()
            return jsonify({"status": "completed"}), 200

        if event_side == "B" and event_type in {"d", "h", "e"}:
            if deal.callback_client_answered:
                deal.callback_status = "connected"
                deal.status = "completed"
                db.commit()
                return jsonify({"status": "completed"}), 200

            if deal.callback_operator_answered:
                deal.callback_status = "client_no_answer"
                deal.status = "manual_check"
                db.commit()
                return jsonify({"status": "client_no_answer"}), 200

            return jsonify({"status": "processed"}), 200

        return jsonify({"status": "processed"}), 200

    except Exception as e:
        db.rollback()
        logger.error("Ошибка обработки call-event: %s", e)
        return jsonify({"status": "error"}), 500

    finally:
        db.close()


@app.route("/webhook/voice/robot-results", methods=["POST"])
def handle_robot_results():
    data = get_json_object()

    if data is None:
        return jsonify({"status": "ignored", "reason": "json_body_must_be_object"}), 200

    call_id = data.get("call_id")

    initial_data = data.get("initialData") or data.get("initial_data") or {}
    if not isinstance(initial_data, dict):
        initial_data = {}

    deal_id = data.get("deal_id") or initial_data.get("deal_id")

    db = SessionLocal()
    try:
        deal = None
        if deal_id:
            try:
                deal = db.query(Deal).filter_by(id=int(deal_id)).first()
            except (ValueError, TypeError):
                pass

        if not deal and call_id:
            call_session = db.query(CallSession).filter_by(local_call_id=str(call_id)).first()
            if call_session: deal = db.query(Deal).filter_by(id=call_session.deal_id).first()
            if not deal: deal = db.query(Deal).filter_by(exolve_call_id=str(call_id)).first()

        if not deal or deal.status in ["realtor_notified", "confirmed", "manual_check"]:
            return jsonify({"status": "ignored"}), 200

        if data.get("status") == "success":
            c_data = data.get("collected_data") or {}

            if not isinstance(c_data, dict):
                c_data = {}

            deal.who_will_live = c_data.get("who_will_live")
            deal.has_pets = c_data.get("has_pets")
            deal.ready_to_move = c_data.get("ready_to_move")
            deal.convenient_view_time = c_data.get("convenient_view_time")
            deal.robot_status = "completed"
            deal.status = "robot_completed"
            db.commit()

            obj = db.query(RealEstateObject).filter_by(id=deal.object_id).first()
            realtor = db.query(Realtor).filter_by(id=deal.realtor_id).first()

            if obj and realtor:
                slots = build_viewing_slots()
                action_links = create_realtor_action_links(db, deal.id, slots)
                db.commit()
                if EmailClient.send_realtor_card(realtor.email, deal.id, obj.address, obj.price, deal.phone, c_data,
                                                 slots, action_links):
                    deal.status = "realtor_notified"
                    db.commit()
                    return jsonify({"status": "ok"}), 200

                invalidate_deal_tokens(db, deal.id)
                deal.status = "manual_check"
                db.commit()
                return jsonify({"status": "manual_check", "reason": "email_failed"}), 200

        deal.robot_status = "failed"
        deal.status = "manual_check"
        db.commit()
        return jsonify({"status": "manual_check"}), 200

    except Exception as e:
        db.rollback()
        logger.error("Ошибка обработки результатов робота: %s", e)
        return jsonify({"status": "error"}), 500

    finally:
        db.close()


@app.route("/api/v1/realtor/action", methods=["GET"])
def show_realtor_action_confirmation():
    token_str = request.args.get("token")
    if not token_str: return render_template_string(REALTOR_RESPONSE_HTML, message="Токен не передан."), 400

    db = SessionLocal()
    try:
        token_record = db.query(ActionToken).filter_by(token=token_str).first()
        if not token_record or token_record.is_used or utc_now() > ensure_aware_utc(token_record.expires_at):
            return render_template_string(REALTOR_RESPONSE_HTML, message="Недействительная ссылка."), 400

        deal = db.query(Deal).filter_by(id=token_record.deal_id).first()
        if not deal or is_deal_action_closed(deal):
            return render_template_string(REALTOR_RESPONSE_HTML, message="Действие уже выполнено."), 400

        return render_template_string(REALTOR_CONFIRM_HTML, message=get_action_description(token_record),
                                      token=token_str), 200
    finally:
        db.close()


@app.route("/api/v1/realtor/action", methods=["POST"])
def execute_realtor_action():
    json_data = request.get_json(silent=True)

    if json_data is None:
        json_data = {}

    if not isinstance(json_data, dict):
        return render_template_string(REALTOR_RESPONSE_HTML, message="JSON body must be an object."), 400

    token_str = request.form.get("token") or json_data.get("token")
    if not token_str: return render_template_string(REALTOR_RESPONSE_HTML, message="Токен не передан."), 400

    db = SessionLocal()
    try:
        token_record = db.query(ActionToken).filter_by(token=token_str).first()
        if not token_record or token_record.is_used or utc_now() > ensure_aware_utc(token_record.expires_at):
            return render_template_string(REALTOR_RESPONSE_HTML, message="Недействительная ссылка."), 400

        deal = db.query(Deal).filter_by(id=token_record.deal_id).first()
        if not deal or is_deal_action_closed(deal):
            return render_template_string(REALTOR_RESPONSE_HTML, message="Действие уже выполнено."), 400

        obj = db.query(RealEstateObject).filter_by(id=deal.object_id).first()
        realtor = db.query(Realtor).filter_by(id=deal.realtor_id).first()
        if not obj or not realtor: return render_template_string(REALTOR_RESPONSE_HTML,
                                                                 message="Объект или риелтор не найдены."), 400

        message, sms_text = "", ""

        if token_record.action in ["confirm_slot_1", "confirm_slot_2"]:
            if not token_record.slot_time:
                return render_template_string(REALTOR_RESPONSE_HTML, message="Отсутствует время показа."), 400

            target_slot = ensure_aware_utc(token_record.slot_time)
            if not check_realtor_availability(db, deal.realtor_id, target_slot):
                return render_template_string(REALTOR_RESPONSE_HTML, message="Слот занят."), 200

            try:
                db.add(ViewingSlot(deal_id=deal.id, realtor_id=realtor.id, selected_slot=target_slot))
                deal.selected_slot = target_slot
                deal.status = "confirmed"
                deal.confirmed_realtor_id = realtor.id
                invalidate_deal_tokens(db, deal.id)
                db.commit()
            except IntegrityError:
                db.rollback()
                return render_template_string(REALTOR_RESPONSE_HTML, message="Слот занят."), 200

            sms_text = f"Просмотр квартиры {obj.address} согласован на {display_slot(target_slot)}."
            message = "Показ зафиксирован."

        elif token_record.action == "call_client":
            call_id = exolve.initiate_callback(operator_phone=realtor.phone, client_phone=deal.phone,
                                               request_description=f"deal_{deal.id}_click",
                                               callback_resource_id=Config.EXOLVE_CALLBACK_RESOURCE_ID)
            deal.exolve_call_id = str(call_id)
            deal.status = "callback_requested"
            create_call_session(db, deal_id=deal.id, local_call_id=str(call_id), purpose="realtor_click")
            invalidate_deal_tokens(db, deal.id)
            db.commit()
            message = "Соединение запущено."

        elif token_record.action == "clarify":
            deal.status = "manual_check"
            invalidate_deal_tokens(db, deal.id)
            db.commit()
            message = "Заявка отправлена диспетчеру."

        else:
            return render_template_string(REALTOR_RESPONSE_HTML, message="Неизвестное действие."), 400

        if sms_text:
            try:
                sms_message_id = exolve.send_sms(deal.phone, sms_text)
                deal.sms_status = "accepted"
                deal.sms_message_id = sms_message_id
                message += " SMS принято к отправке."
            except Exception as sms_error:
                logger.error("SMS не удалось отправить по сделке %s: %s", deal.id, sms_error)
                deal.sms_status = "failed"
                message += " SMS не отправилось, но показ сохранён."
            db.commit()

        return render_template_string(REALTOR_RESPONSE_HTML, message=message), 200

    except Exception as e:
        db.rollback()
        logger.error("Ошибка действия риелтора: %s", e)
        return render_template_string(REALTOR_RESPONSE_HTML, message="Ошибка проведения операции."), 500

    finally:
        db.close()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=Config.PORT, debug=Config.DEBUG)