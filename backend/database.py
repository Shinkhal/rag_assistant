from functools import lru_cache
from sqlalchemy.pool import NullPool
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from backend.config import get_settings

class Base(DeclarativeBase):
    pass

@lru_cache
def session_factory():
    settings = get_settings()
    options = {"pool_pre_ping": True}
    if settings.database_null_pool:
        options["poolclass"] = NullPool
    else:
        options.update(pool_size=settings.database_pool_size,
                       max_overflow=settings.database_max_overflow,
                       pool_recycle=settings.database_pool_recycle)
    engine = create_engine(settings.database_url, **options)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

def get_db():
    with session_factory()() as db:
        yield db
