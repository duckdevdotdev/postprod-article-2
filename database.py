from datetime import datetime, timezone
from sqlalchemy import (
    create_engine, Column, Integer, String, Boolean,
    DateTime, ForeignKey, UniqueConstraint,
)
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
from config import Config

def utc_now() -> datetime:
    return datetime.now(timezone.utc)

engine = create_engine(
    Config.DATABASE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in Config.DATABASE_URL else {}
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class Realtor(Base):
    __tablename__ = "realtors"
    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    phone = Column(String(20), nullable=False)
    email = Column(String(100), nullable=False)
    is_backup = Column(Boolean, default=False)


class RealEstateObject(Base):
    __tablename__ = "objects"
    id = Column(Integer, primary_key=True)
    address = Column(String(255), nullable=False)
    price = Column(Integer, nullable=False)
    realtor_id = Column(Integer, ForeignKey("realtors.id"), nullable=True)
    backup_realtor_id = Column(Integer, ForeignKey("realtors.id"), nullable=True)

    realtor = relationship("Realtor", foreign_keys=[realtor_id])
    backup_realtor = relationship("Realtor", foreign_keys=[backup_realtor_id])


class Deal(Base):
    """Модель сделки."""
    __tablename__ = "deals"
    id = Column(Integer, primary_key=True)
    phone = Column(String(20), nullable=False)
    object_id = Column(Integer, ForeignKey("objects.id"), nullable=True)
    deal_type = Column(String(20), nullable=False)
    source = Column(String(50), nullable=True)

    status = Column(String(50), default="lead_received")
    callback_status = Column(String(50), nullable=True)
    robot_status = Column(String(50), nullable=True)
    sms_status = Column(String(50), nullable=True)
    sms_message_id = Column(String(100), nullable=True)

    idempotency_key = Column(String(64), nullable=False, index=True)

    realtor_id = Column(Integer, ForeignKey("realtors.id"), nullable=True)
    confirmed_realtor_id = Column(Integer, ForeignKey("realtors.id"), nullable=True)

    exolve_call_id = Column(String(100), nullable=True, index=True)
    callback_attempt = Column(Integer, default=0)
    callback_last_error = Column(String(255), nullable=True)

    callback_operator_answered = Column(Boolean, default=False)
    callback_client_answered = Column(Boolean, default=False)

    who_will_live = Column(String(255), nullable=True)
    has_pets = Column(String(100), nullable=True)
    ready_to_move = Column(String(255), nullable=True)
    convenient_view_time = Column(String(255), nullable=True)

    selected_slot = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class ViewingSlot(Base):
    """Забронированные слоты показов."""
    __tablename__ = "viewing_slots"
    id = Column(Integer, primary_key=True)
    deal_id = Column(Integer, ForeignKey("deals.id"), nullable=False)
    realtor_id = Column(Integer, ForeignKey("realtors.id"), nullable=False)
    selected_slot = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now)

    __table_args__ = (
        UniqueConstraint("realtor_id", "selected_slot", name="uq_realtor_selected_slot"),
    )


class CallSession(Base):
    """Связка сделки и звонка Exolve."""
    __tablename__ = "call_sessions"
    id = Column(Integer, primary_key=True)
    deal_id = Column(Integer, ForeignKey("deals.id"), nullable=False)
    provider = Column(String(50), default="exolve")
    purpose = Column(String(50), nullable=False)

    request_description = Column(String(100), nullable=True, index=True)
    local_call_id = Column(String(100), nullable=True, index=True)
    uid = Column(String(100), nullable=True, index=True)

    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), default=utc_now)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class ActionToken(Base):
    """Одноразовые токены для ссылок в email."""
    __tablename__ = "action_tokens"
    token = Column(String(64), primary_key=True)
    deal_id = Column(Integer, ForeignKey("deals.id"), nullable=False)
    action = Column(String(50), nullable=False)
    slot_time = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    is_used = Column(Boolean, default=False)


def init_db():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        # Тестовые данные для локального запуска
        if db.query(Realtor).count() == 0:
            main_realtor = Realtor(name="Алексей Смирнов", phone="79991112233", email="alex@example.com")
            backup_realtor = Realtor(name="Ольга Ковалева", phone="79992223344", email="olga@example.com", is_backup=True)
            db.add_all([main_realtor, backup_realtor])
            db.commit()

            demo_object = RealEstateObject(
                address="г. Москва, Новый Арбат, д. 15, кв. 102",
                price=85000,
                realtor_id=main_realtor.id,
                backup_realtor_id=backup_realtor.id
            )
            db.add(demo_object)
            db.commit()
    finally:
        db.close()