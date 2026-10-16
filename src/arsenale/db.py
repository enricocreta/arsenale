"""Audit storage. SQLite for v0.1; set ARSENALE_DB_URL to point at Postgres later."""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import DateTime, Float, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

DEFAULT_DB = Path(os.environ.get("ARSENALE_DATA_DIR", Path.home() / ".arsenale")) / "arsenale.db"


class Base(DeclarativeBase):
    pass


class Audit(Base):
    __tablename__ = "audits"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=lambda: datetime.now(timezone.utc))
    product: Mapped[str] = mapped_column(String(200))
    filename: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16))
    confirmed_share: Mapped[float] = mapped_column(Float)
    margin: Mapped[float] = mapped_column(Float, default=0.0)
    result_json: Mapped[str] = mapped_column(Text)
    plan_json: Mapped[str] = mapped_column(Text)

    @property
    def result(self) -> dict:
        return json.loads(self.result_json)

    @property
    def plan(self) -> dict:
        return json.loads(self.plan_json)


def make_sessionmaker(url: str | None = None) -> sessionmaker[Session]:
    url = url or os.environ.get("ARSENALE_DB_URL")
    if not url:
        DEFAULT_DB.parent.mkdir(parents=True, exist_ok=True)
        url = f"sqlite:///{DEFAULT_DB}"
    kw = {}
    if url in ("sqlite://", "sqlite:///:memory:"):
        from sqlalchemy.pool import StaticPool
        kw = {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
    elif url.startswith("sqlite"):
        kw = {"connect_args": {"check_same_thread": False}}
    engine = create_engine(url, future=True, **kw)
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


def save_audit(sm: sessionmaker[Session], *, product: str, filename: str, result: dict, plan: dict,
               margin: float) -> Audit:
    with sm() as s:
        a = Audit(product=product, filename=filename, status=result["status"],
                  confirmed_share=result["shares"]["confirmed"], margin=margin,
                  result_json=json.dumps(result), plan_json=json.dumps(plan))
        s.add(a)
        s.commit()
        return a


def get_audit(sm: sessionmaker[Session], audit_id: str) -> Audit | None:
    with sm() as s:
        return s.get(Audit, audit_id)


def recent_audits(sm: sessionmaker[Session], limit: int = 20) -> list[Audit]:
    with sm() as s:
        return list(s.scalars(select(Audit).order_by(Audit.created_at.desc()).limit(limit)))


def delete_audit(sm: sessionmaker[Session], audit_id: str) -> bool:
    with sm() as s:
        a = s.get(Audit, audit_id)
        if not a:
            return False
        s.delete(a)
        s.commit()
        return True


# ---------------------------------------------------------------- supplier lists (terminal)
class SupplierList(Base):
    """A client's own supplier base, matched to the registry. Stays in this database only."""
    __tablename__ = "supplier_lists"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=lambda: datetime.now(timezone.utc))
    name: Mapped[str] = mapped_column(String(200))
    filename: Mapped[str] = mapped_column(String(255))
    rows_json: Mapped[str] = mapped_column(Text)   # [{row, name, vat, spend, firm_id, method, score}]

    @property
    def rows(self) -> list[dict]:
        return json.loads(self.rows_json)


def save_list(sm: sessionmaker[Session], *, name: str, filename: str, rows: list[dict]) -> SupplierList:
    with sm() as s:
        x = SupplierList(name=name, filename=filename, rows_json=json.dumps(rows))
        s.add(x)
        s.commit()
        return x


def get_list(sm: sessionmaker[Session], list_id: str) -> SupplierList | None:
    with sm() as s:
        return s.get(SupplierList, list_id)


def recent_lists(sm: sessionmaker[Session], limit: int = 20) -> list[SupplierList]:
    with sm() as s:
        return list(s.scalars(select(SupplierList).order_by(SupplierList.created_at.desc()).limit(limit)))


def delete_list(sm: sessionmaker[Session], list_id: str) -> bool:
    with sm() as s:
        x = s.get(SupplierList, list_id)
        if not x:
            return False
        s.delete(x)
        s.commit()
        return True
