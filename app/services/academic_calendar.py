from datetime import date
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.models.academic_calendar import AcademicCalendarYear
from app.utils.academic_calendar import TERM_SCHEDULE, current_academic_period


class CalendarTerm(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    term: int = Field(ge=1, le=3, strict=True)
    start_date: date
    end_date: date
    instruction_weeks: int = Field(ge=1, le=20, strict=True)
    holiday_after_weeks: int = Field(ge=0, le=16, strict=True)
    holiday_after: str = Field(min_length=1, max_length=100)


class CalendarSave(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)
    terms: list[CalendarTerm] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def ordered_terms(self):
        if [term.term for term in self.terms] != [1, 2, 3]:
            raise ValueError("Include Terms 1, 2 and 3 once, in order")
        for index, term in enumerate(self.terms):
            if term.end_date < term.start_date:
                raise ValueError(f"Term {term.term}: closing date must be on or after opening date")
            if index and term.start_date <= self.terms[index - 1].end_date:
                raise ValueError("Term dates must be in order and must not overlap")
        return self


class TermInfo(BaseModel):
    term: int
    months: str
    instruction_weeks: int
    holiday_after_weeks: int
    holiday_after: str
    start_date: date | None = None
    end_date: date | None = None


class AcademicCalendar(BaseModel):
    academic_year: int
    current_term: int
    terms: list[TermInfo]
    revision: int
    is_saved: bool


def term_schedule(db, year):
    record = db.get(AcademicCalendarYear, year)
    return record.terms if record else [dict(term) for term in TERM_SCHEDULE]


def calendar_view(db, year):
    record = db.get(AcademicCalendarYear, year)
    today = date.today()
    # For another year the first term is the neutral reporting selection.
    current = current_academic_period(today, db=db)[1] if year == today.year else 1
    return {"academic_year": year, "current_term": current, "terms": term_schedule(db, year),
            "revision": record.revision if record else 0, "is_saved": record is not None}
