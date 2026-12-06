from datetime import datetime, timezone
import uuid
from sqlalchemy import (
    Column,
    String,
    Integer,
    Float,
    Boolean,
    Text,
    DateTime,
    ForeignKey,
    JSON,
    create_engine,
    inspect,
    text,
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker
from backend.config.settings import settings

Base = declarative_base()

def get_utc_now():
    return datetime.now(timezone.utc)

def generate_uuid():
    return str(uuid.uuid4())

class Project(Base):
    __tablename__ = "projects"

    id = Column(String, primary_key=True, default=generate_uuid)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    # "local" or "remote"
    project_type = Column(String(50), nullable=False, default="local")
    # Path to repository or local workspace
    path = Column(String(1024), nullable=False)
    remote_url = Column(String(1024), nullable=True)
    default_branch = Column(String(100), default="main")
    detected_frameworks = Column(JSON, default=list)
    detected_languages = Column(JSON, default=list)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now)

    sessions = relationship("Session", back_populates="project", cascade="all, delete-orphan")
    memories = relationship("ProjectMemory", back_populates="project", cascade="all, delete-orphan")
    repo_index = relationship("RepoIndex", back_populates="project", cascade="all, delete-orphan", uselist=False)


class Session(Base):
    __tablename__ = "sessions"

    id = Column(String, primary_key=True, default=generate_uuid)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    title = Column(String(255), default="New Session")
    provider = Column(String(50), default="mock")
    model = Column(String(100), default="mock-model")
    # Supervised, Autonomous, Custom
    approval_mode = Column(String(50), default="Supervised")
    custom_approval_rules = Column(JSON, default=dict)
    # "standard" | "advanced" (documentation -> reviewed plan -> project framework / Ghidra + REA research / source analysis).
    # Older databases hold "reverse_engineering"; init_db() renames it.
    # "3d_modeling" is the third value: Blender / SolidCraft tools (backend.cad_3d_bridge). String(32) already fits it, so no new column type.
    mode = Column(String(32), default="standard")
    # 3D modeling mode only: which CAD back-end the agent should prefer - "auto" | "blender" | "solidcraft"
    active_3d_engine = Column(String(16), default="auto")
    # True = no step limit (the 60-step budget and its two +30 auto-extensions are not applied)
    unlimited_steps = Column(Boolean, default=False)
    # Custom step limit for this session (whole number). NULL = the default from Settings, else the built-in 60 (+30 +30 auto-extension).
    step_limit = Column(Integer, nullable=True)
    # Reverse-engineering state: objective, documentation digest, approved plan with per-step status
    re_state = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now)

    project = relationship("Project", back_populates="sessions")
    messages = relationship("Message", back_populates="session", cascade="all, delete-orphan")
    tasks = relationship("Task", back_populates="session", cascade="all, delete-orphan")
    usage_records = relationship("UsageRecord", back_populates="session", cascade="all, delete-orphan")


class Message(Base):
    __tablename__ = "messages"

    id = Column(String, primary_key=True, default=generate_uuid)
    session_id = Column(String, ForeignKey("sessions.id"), nullable=False)
    # user, assistant, system, tool
    role = Column(String(50), nullable=False)
    content = Column(Text, nullable=False)
    tool_call_id = Column(String(255), nullable=True)
    tool_calls = Column(JSON, nullable=True)
    # Pictures attached to a user message: [{"mime": "image/png", "data": "<base64>", "name": "shot.png"}]
    images = Column(JSON, nullable=True)
    # Documents dropped onto the chat (TXT / MD / PDF): [{"name": "spec.pdf", "kind": "pdf", "text": "<extracted>", "chars": 1234, "pages": 7}]
    documents = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)

    session = relationship("Session", back_populates="messages")


class Task(Base):
    __tablename__ = "tasks"

    id = Column(String, primary_key=True, default=generate_uuid)
    session_id = Column(String, ForeignKey("sessions.id"), nullable=False)
    prompt = Column(Text, nullable=False)
    # Created, Planning, Awaiting approval, Running, Paused, Switching provider, Validating, Completed, Failed, Cancelled
    status = Column(String(50), default="Created")
    provider = Column(String(50), default="mock")
    model = Column(String(100), default="mock-model")
    iteration = Column(Integer, default=0)
    max_iterations = Column(Integer, default=60)
    plan_summary = Column(Text, nullable=True)
    result_summary = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now)

    session = relationship("Session", back_populates="tasks")
    steps = relationship("TaskStep", back_populates="task", cascade="all, delete-orphan")
    tool_executions = relationship("ToolExecution", back_populates="task", cascade="all, delete-orphan")
    checkpoints = relationship("Checkpoint", back_populates="task", cascade="all, delete-orphan")


class TaskStep(Base):
    __tablename__ = "task_steps"

    id = Column(String, primary_key=True, default=generate_uuid)
    task_id = Column(String, ForeignKey("tasks.id"), nullable=False)
    step_number = Column(Integer, nullable=False)
    description = Column(Text, nullable=False)
    # pending, in_progress, completed, failed, skipped
    status = Column(String(50), default="pending")
    result = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now)

    task = relationship("Task", back_populates="steps")


class ToolExecution(Base):
    __tablename__ = "tool_executions"

    id = Column(String, primary_key=True, default=generate_uuid)
    task_id = Column(String, ForeignKey("tasks.id"), nullable=False)
    tool_call_id = Column(String(255), nullable=True)
    tool_name = Column(String(100), nullable=False)
    parameters = Column(JSON, default=dict)
    # pending_approval, approved, rejected, executing, completed, failed
    status = Column(String(50), default="completed")
    requires_approval = Column(Boolean, default=False)
    approval_prompt = Column(Text, nullable=True)
    output = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    execution_time_seconds = Column(Float, default=0.0)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)

    task = relationship("Task", back_populates="tool_executions")


class Checkpoint(Base):
    __tablename__ = "checkpoints"

    id = Column(String, primary_key=True, default=generate_uuid)
    task_id = Column(String, ForeignKey("tasks.id"), nullable=False)
    step_number = Column(Integer, nullable=False)
    state_snapshot = Column(JSON, nullable=False)
    description = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)

    task = relationship("Task", back_populates="checkpoints")


class UsageRecord(Base):
    __tablename__ = "usage_records"

    id = Column(String, primary_key=True, default=generate_uuid)
    session_id = Column(String, ForeignKey("sessions.id"), nullable=False)
    task_id = Column(String, ForeignKey("tasks.id"), nullable=True)
    # Which API key (ProviderAccount) paid for this call. NULL on records made before per-key tracking existed.
    account_id = Column(String, nullable=True, index=True)
    provider = Column(String(50), nullable=False)
    model = Column(String(100), nullable=False)
    is_simulated = Column(Boolean, default=False)
    is_estimated = Column(Boolean, default=False)
    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    total_tokens = Column(Integer, default=0)
    cost_usd = Column(Float, default=0.0)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)

    session = relationship("Session", back_populates="usage_records")


class ProjectMemory(Base):
    __tablename__ = "project_memories"

    id = Column(String, primary_key=True, default=generate_uuid)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    key = Column(String(100), nullable=False)
    category = Column(String(50), default="general")
    content = Column(Text, nullable=False)
    metadata_info = Column(JSON, default=dict)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now)

    project = relationship("Project", back_populates="memories")


class RepoIndex(Base):
    """
    Persistent "environment understanding" of a project's workspace (file map + symbols).
    One row per project, kept in the database (never written into the user's repository), refreshed
    incrementally so new sessions and restarts do not have to rescan.
    """
    __tablename__ = "repo_indexes"

    id = Column(String, primary_key=True, default=generate_uuid)
    project_id = Column(String, ForeignKey("projects.id"), unique=True, nullable=False)
    workspace_path = Column(String(1024), nullable=False)   # index is only valid for the path it was built from
    version = Column(Integer, nullable=False, default=1)    # bump when the stored format changes
    file_count = Column(Integer, default=0)
    folder_count = Column(Integer, default=0)
    data = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now)       # last time file content changed
    last_checked_at = Column(DateTime(timezone=True), default=get_utc_now)  # last time it was verified against disk

    project = relationship("Project", back_populates="repo_index")


class ProviderSetting(Base):
    __tablename__ = "provider_settings"

    id = Column(String, primary_key=True, default=generate_uuid)
    provider_name = Column(String(50), unique=True, nullable=False)
    enabled = Column(Boolean, default=True)
    encrypted_api_key = Column(String(1024), nullable=True)
    base_url = Column(String(1024), nullable=True)
    models = Column(JSON, default=list)
    default_model = Column(String(100), nullable=True)
    priority = Column(Integer, default=100)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now)


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key = Column(String(100), primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now)


class ProviderAccount(Base):
    __tablename__ = "provider_accounts"

    id = Column(String, primary_key=True, default=generate_uuid)
    provider_name = Column(String(50), nullable=False) # e.g. openai, anthropic, gemini, mock
    label = Column(String(100), nullable=False) # e.g. "OpenAI (Primary)", "OpenAI (Backup)"
    encrypted_api_key = Column(String(1024), nullable=True)
    base_url = Column(String(1024), nullable=True)
    default_model = Column(String(100), nullable=True)
    priority_order = Column(Integer, default=0)
    enabled = Column(Boolean, default=True)
    status = Column(String(50), default="available") # available, rate_limited, error
    rate_limit_reason = Column(Text, nullable=True)
    reset_at = Column(DateTime(timezone=True), nullable=True)
    # Latest x-ratelimit-* snapshot the provider sent for this key: {"requests": {...}, "tokens": {...}, "captured_at": iso}
    limits_info = Column(JSON, nullable=True)
    rate_limit_delay_seconds = Column(Float, default=2.0)
    rate_limit_delay_manual = Column(Boolean, default=False)
    rate_limit_delay_updated_at = Column(DateTime(timezone=True), default=get_utc_now)
    # Learned pacing (auto mode). `rate_limit_delay_seconds` is the learned LIMIT = median of the last 200 delays that did not
    # trigger a rate limit (`rate_limit_samples`). `rate_limit_probe_seconds` is the delay actually used between calls: it is
    # lowered by 0.1 s after every 10 good calls and raised by 0.2 s whenever a rate limit happens. Never reset by the clock.
    rate_limit_samples = Column(JSON, nullable=True)
    rate_limit_probe_seconds = Column(Float, nullable=True)
    rate_limit_ok_streak = Column(Integer, default=0)
    last_call_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=get_utc_now)
    updated_at = Column(DateTime(timezone=True), default=get_utc_now, onupdate=get_utc_now)

# Engine & Session Setup
engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False} if "sqlite" in settings.database_url else {},
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Columns added after the first release. create_all() never alters an existing table, so these are added in place
# (idempotent) - an existing database keeps all its data and simply gains the new columns on next start.
_ADDED_COLUMNS = [
    ("sessions", "mode", "VARCHAR(32) DEFAULT 'standard'"),
    ("sessions", "unlimited_steps", "BOOLEAN DEFAULT 0"),
    ("sessions", "step_limit", "INTEGER"),
    ("sessions", "re_state", "JSON"),
    ("sessions", "active_3d_engine", "VARCHAR(16) DEFAULT 'auto'"),
    ("messages", "images", "JSON"),
    ("messages", "documents", "JSON"),
    ("usage_records", "account_id", "VARCHAR"),
    ("provider_accounts", "limits_info", "JSON"),
    ("provider_accounts", "rate_limit_delay_seconds", "FLOAT"),
    ("provider_accounts", "rate_limit_delay_manual", "BOOLEAN"),
    ("provider_accounts", "rate_limit_delay_updated_at", "DATETIME"),
    ("provider_accounts", "last_call_at", "DATETIME"),
    ("provider_accounts", "rate_limit_samples", "JSON"),
    ("provider_accounts", "rate_limit_probe_seconds", "FLOAT"),
    ("provider_accounts", "rate_limit_ok_streak", "INTEGER DEFAULT 0"),
]

def _ensure_columns():
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    for table, column, ddl in _ADDED_COLUMNS:
        if table not in tables:
            continue
        if column in {c["name"] for c in insp.get_columns(table)}:
            continue
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
    if "sessions" in tables:
        with engine.begin() as conn:
            conn.execute(text("UPDATE sessions SET mode = 'advanced' WHERE mode = 'reverse_engineering'"))
    if "usage_records" in tables:
        with engine.begin() as conn:
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_usage_records_account_id ON usage_records (account_id)"))


def init_db():
    Base.metadata.create_all(bind=engine)
    _ensure_columns()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
