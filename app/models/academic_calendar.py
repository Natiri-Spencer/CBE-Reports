from sqlalchemy import Column, Integer, JSON, CheckConstraint
from app.core.database import Base


class AcademicCalendarYear(Base):
    __tablename__ = "academic_calendars"
    academic_year = Column(Integer, primary_key=True)
    revision = Column(Integer, nullable=False)
    terms = Column(JSON, nullable=False)
    __table_args__ = (
        CheckConstraint("academic_year BETWEEN 2000 AND 2200", name="ck_calendar_year"),
        CheckConstraint("revision >= 1", name="ck_calendar_revision"),
    )
