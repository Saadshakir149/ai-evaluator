from datetime import datetime
import uuid
from contextlib import contextmanager

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import scoped_session, sessionmaker

Base = declarative_base()


class Project(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(36), nullable=False)
    filename = Column(String(255), nullable=False)
    file_path = Column(String(500))
    extracted_text = Column(Text)
    extraction_method = Column(String(20))  # "digital" or "ocr"
    status = Column(String(20), default="pending")  # pending, processing, completed, failed
    uploaded_at = Column(DateTime, default=datetime.now)
    processed_at = Column(DateTime)


class Evaluation(Base):
    __tablename__ = "evaluations"

    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id"))
    project_name = Column(String(500))
    student_name = Column(String(500))
    domain = Column(String(100))
    c1_score = Column(Float)
    c2_score = Column(Float)
    c3_score = Column(Float)
    c4_score = Column(Float)
    c1_band = Column(String(20))
    c2_band = Column(String(20))
    c3_band = Column(String(20))
    c4_band = Column(String(20))
    c1_note = Column(Text)
    c2_note = Column(Text)
    c3_note = Column(Text)
    c4_note = Column(Text)
    localization_bonus = Column(Integer, default=0)
    weighted_total = Column(Float)
    score_40_scale = Column(Float)
    category = Column(String(20))  # YELLOW, BLUE, GREEN, GREY, RED
    category_reason = Column(Text)
    verdict = Column(String(50))  # Strong Shortlist, Borderline, Do Not Shortlist, Refer to Domain Expert
    confidence = Column(String(10))  # HIGH, MEDIUM, LOW
    flags = Column(Text)  # JSON array
    judge_style_remark = Column(Text)
    recommendation = Column(Text)
    prototype_status = Column(String(20))  # EXISTS, MISSING, PARTIAL
    market_competitor = Column(String(255))
    rescue_potential = Column(String(10))  # NONE, LOW, HIGH
    rescue_note = Column(Text)
    full_json = Column(Text)
    ranking = Column(Integer)
    human_override = Column(Boolean, default=False)
    human_score = Column(Float)
    human_remarks = Column(Text)
    created_at = Column(DateTime, default=datetime.now)


class QueueJob(Base):
    __tablename__ = "queue_jobs"

    id = Column(Integer, primary_key=True)
    session_id = Column(String(36), nullable=False)
    project_id = Column(Integer, ForeignKey("projects.id"))
    status = Column(String(20), default="waiting")  # waiting, processing, done, failed
    attempt = Column(Integer, default=0)
    error_message = Column(Text)
    queued_at = Column(DateTime, default=datetime.now)
    started_at = Column(DateTime)
    completed_at = Column(DateTime)


class Session(Base):
    __tablename__ = "sessions"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String(255))
    total_files = Column(Integer, default=0)
    processed = Column(Integer, default=0)
    failed = Column(Integer, default=0)
    status = Column(String(20), default="uploading")
    created_at = Column(DateTime, default=datetime.now)
    completed_at = Column(DateTime)


# Database setup
engine = create_engine(
    "sqlite:///ash_evaluations.db",
    echo=False,
    connect_args={"check_same_thread": False},
)
SessionLocal = scoped_session(sessionmaker(bind=engine, autoflush=False, autocommit=False))


def init_db():
    Base.metadata.create_all(engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
        SessionLocal.remove()


@contextmanager
def get_db_session():
    """Context-managed session for non-dependency usage."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
        SessionLocal.remove()


def open_db_session():
    return SessionLocal()


def close_db_session(db):
    if db is not None:
        db.close()
        SessionLocal.remove()
