"""SQLite 엔진 생성.

SQLite는 foreign key 검사가 연결마다 기본으로 꺼져 있다. 연결이 만들어질 때마다
PRAGMA foreign_keys=ON을 실행하지 않으면 FK 제약이 조용히 무시된다 (AC-04.4).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from sqlalchemy import DDL, Engine, create_engine, event
from sqlalchemy.dialects import sqlite
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateTable

from agentflow.persistence.schema import Base


def _on_connect(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def make_engine(db_path: Path | str) -> Engine:
    """파일 DB 엔진을 만든다. 파일 DB에는 WAL을 켠다 (ADR-0007)."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path}")
    event.listen(engine, "connect", _on_connect)
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
    return engine


class SchemaMismatchError(Exception):
    """기존 DB 파일의 스키마(테이블, 트리거)가 현재 코드와 다름. 조용히 진행하지 않는다."""


def schema_version() -> int:
    """테이블 정의와 트리거 DDL에서 계산한 스키마 지문 (PRAGMA user_version에 저장).

    트리거는 테이블 생성 시에만 설치되므로, 코드의 전이 표나 트리거가 바뀐 뒤 옛 DB를 열면
    저장 계층의 방어가 조용히 빠진다 (추적표 K4, v2 리뷰 2회차 지적). 지문이 다르면 거부한다.
    """
    dialect = sqlite.dialect()
    parts: list[str] = []
    for table in Base.metadata.sorted_tables:
        parts.append(str(CreateTable(table).compile(dialect=dialect)))
        parts.extend(str(DDL(ddl.statement)) for ddl in _ddl_listeners(table))
    digest = hashlib.sha256("\n".join(parts).encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def _ddl_listeners(table: Any) -> list[DDL]:
    """테이블의 after_create에 등록된 트리거 DDL.

    처음 구현은 리스너의 __self__를 찾아 트리거를 하나도 찾지 못했다 (지문에서 트리거가 빠짐).
    v2 리뷰 3회차 리뷰 B의 지적으로 확인. DDL 객체가 리스너로 직접 등록된다.
    """
    return [fn for fn in table.dispatch.after_create if isinstance(fn, DDL)]


def init_db(engine: Engine) -> None:
    expected = schema_version()
    with engine.connect() as conn:
        has_tables = bool(
            conn.exec_driver_sql("SELECT count(*) FROM sqlite_master WHERE type='table'").scalar()
        )
        current = conn.exec_driver_sql("PRAGMA user_version").scalar()
    if has_tables and current != expected:
        raise SchemaMismatchError(
            f"DB 스키마 지문 {current}이(가) 현재 코드 {expected}와 다름. "
            "새 DB를 쓰거나 마이그레이션이 필요하다"
        )
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"PRAGMA user_version = {int(expected)}")


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)
