from app.core.privacy import stream_pdf
from fastapi import APIRouter, Depends, HTTPException, Response, Query
from sqlalchemy.orm import Session
from pydantic import BaseModel, ConfigDict, Field
from typing import Annotated, List, Dict, Optional, Literal
from io import BytesIO
from datetime import date
from uuid import UUID, uuid4
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import func

from app.core.database import get_db
from app.core.auth import admin_only
from app.models.fee import Fee, FeePayment, FeeCategory
from app.models.admin_activity import AdminActivity
from app.models.learner import Learner
from app.models.api import Page
from app.core.idempotency import IdempotencyKey, execute_once
from app.utils.academic_calendar import TERM_SCHEDULE, current_academic_period, validate_term
from app.models.academic_calendar import AcademicCalendarYear
from app.services.academic_calendar import AcademicCalendar, CalendarSave, calendar_view, term_schedule

router = APIRouter()
BUILTIN_CATEGORIES = {"pta": "PTA", "remedials": "Remedials", "welfare": "Welfare", "lunch": "Lunch", "school": "School"}


class CategoryName(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=40, pattern=r"^[^\r\n\t]+$")


class CategoryStatus(BaseModel):
    active: bool


class CategoryView(CategoryName, CategoryStatus):
    model_config = ConfigDict(from_attributes=True)
    code: str


def fee_categories(db):
    categories = {code: CategoryView(code=code, label=label, active=True) for code, label in BUILTIN_CATEGORIES.items()}
    categories.update((row.code, CategoryView.model_validate(row)) for row in db.query(FeeCategory).order_by(FeeCategory.label).all())
    return categories


@router.get("/categories", response_model=list[CategoryView], operation_id="list_fee_categories")
def list_fee_categories(db: Session = Depends(get_db), admin=Depends(admin_only)):
    return list(fee_categories(db).values())


@router.post("/categories", response_model=CategoryView, operation_id="add_fee_category")
def add_fee_category(body: CategoryName, idempotency_key: IdempotencyKey, db: Session = Depends(get_db), admin=Depends(admin_only)):
    def add():
        if any(category.label.casefold() == body.label.casefold() for category in fee_categories(db).values()):
            raise HTTPException(409, "That category already exists. Restore it if it was removed.")
        row = FeeCategory(code=uuid4().hex, label=body.label, active=True)
        db.add(row)
        return CategoryView.model_validate(row).model_dump()
    return execute_once(db, admin.id, "fees:category:add", idempotency_key, body.model_dump(), add)


@router.put("/categories/{code}", response_model=CategoryView, operation_id="set_fee_category_status")
def set_fee_category_status(code: str, body: CategoryStatus, idempotency_key: IdempotencyKey,
                            db: Session = Depends(get_db), admin=Depends(admin_only)):
    def update():
        category = fee_categories(db).get(code)
        if category is None:
            raise HTTPException(404, "Fee category not found")
        db.merge(FeeCategory(code=code, label=category.label, active=body.active))
        return category.model_copy(update={"active": body.active}).model_dump()
    return execute_once(db, admin.id, "fees:category:status", idempotency_key, {"code": code, **body.model_dump()}, update)


class FeeSummaryAll(BaseModel):
    total_learners: int
    total_required: float
    total_paid: float
    total_balance: float


class FeeGroupSummary(BaseModel):
    grade: str | None = None
    category: str | None = None
    total_required: float
    collected: float
    balance: float
    num_learners: int


class FeeDeleted(BaseModel):
    message: str


def require_term(term: int) -> int:
    try:
        return validate_term(term)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def require_period(academic_year: int, term: int):
    require_term(term)
    if term == 0 and academic_year != 0:
        raise HTTPException(status_code=422, detail="Legacy term 0 must use academic_year 0")
    if term != 0 and academic_year < 2000:
        raise HTTPException(status_code=422, detail="Academic year must be 2000 or later")


def filter_period(query, academic_year: Optional[int], term: Optional[int]):
    if academic_year is not None:
        query = query.filter(Fee.academic_year == academic_year)
    if term is not None:
        require_term(term)
        query = query.filter(Fee.term == term)
    return query

class FeeCreate(BaseModel):
    model_config = ConfigDict(from_attributes=True, str_strip_whitespace=True, allow_inf_nan=False, extra="forbid")
    learner_id: UUID
    grade: str = Field(..., min_length=1, max_length=50)
    academic_year: int = Field(default_factory=lambda: current_academic_period()[0], ge=0, le=2200)
    term: int = Field(default_factory=lambda: current_academic_period()[1], ge=0, le=3)
    pta_required: float = Field(0.0, ge=0)
    remedials_required: float = Field(0.0, ge=0)
    welfare_required: float = Field(0.0, ge=0)
    lunch_required: float = Field(0.0, ge=0)
    school_required: float = Field(0.0, ge=0)
    custom_charges: dict[str, Annotated[float, Field(ge=0, allow_inf_nan=False)]] = Field(default_factory=dict)


class FeeRecord(FeeCreate):
    id: int
    learner_name: str
    pta_fee: float
    remedials_fee: float
    welfare_fee: float
    lunch_fee: float
    school_fee: float
    total_required: float
    total_paid: float
    total_balance: float
    custom_paid: dict[str, float] = Field(default_factory=dict)


class GradeTermFee(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grade: Literal["7", "8", "9"]
    academic_year: int = Field(ge=2000, le=2200)
    term: int = Field(ge=1, le=3)
    total_cents: int = Field(strict=True, ge=0, le=999_999_999_999)


class PaymentCreate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, str_strip_whitespace=True, extra="forbid")
    category: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9]+$")
    amount: float = Field(..., gt=0)
    payment_date: date
    reference: Optional[str] = Field(None, max_length=120)
    note: Optional[str] = None


class PaymentRecord(BaseModel):
    id: int
    fee_id: int
    category: str
    amount: float
    payment_date: Optional[date]
    reference: Optional[str]
    note: Optional[str]
    is_opening_balance: bool

    class Config:
        from_attributes = True


# -------------------------------
# Helper: totals calculation
# -------------------------------
def calculate_totals(fee: Fee):
    fee.total_required = (
        fee.pta_required +
        fee.remedials_required +
        fee.welfare_required +
        fee.lunch_required +
        fee.school_required + sum((fee.custom_charges or {}).values())
    )
    fee.total_paid = (
        fee.pta_fee +
        fee.remedials_fee +
        fee.welfare_fee +
        fee.lunch_fee +
        fee.school_fee + sum((fee.custom_paid or {}).values())
    )
    fee.total_balance = fee.total_required - fee.total_paid


def grade_labels(grade: str) -> list[str]:
    return [grade, f"grade {grade}", f"grade{grade}"]


def charge_values(record, db, previous):
    values = record.model_dump()
    categories = fee_categories(db)
    custom = dict(previous.custom_charges or {}) if previous else {}
    for code, amount in record.custom_charges.items():
        category = categories.get(code)
        if code in BUILTIN_CATEGORIES or category is None:
            raise HTTPException(422, "Unknown custom fee category")
        if not category.active and amount > custom.get(code, 0):
            raise HTTPException(422, f"Restore {category.label} before increasing its charge.")
        custom[code] = amount
    for code in BUILTIN_CATEGORIES:
        field = f"{code}_required"
        if not categories[code].active:
            old_amount = getattr(previous, field) if previous else 0
            if field not in record.model_fields_set:
                values[field] = old_amount
            elif values[field] > old_amount:
                raise HTTPException(422, f"Restore {categories[code].label} before increasing its charge.")
    values["custom_charges"] = custom
    return values


@router.post("/grade-term", response_model=list[FeeRecord], operation_id="apply_grade_term_fee")
def apply_grade_term_fee(record: GradeTermFee, idempotency_key: IdempotencyKey,
                         db: Session = Depends(get_db), admin=Depends(admin_only)):
    def apply():
        if not fee_categories(db)["school"].active:
            raise HTTPException(422, "Restore the School category before applying a grade-wide fee total.")
        period = db.query(Fee).filter_by(academic_year=record.academic_year, term=record.term)
        labels = grade_labels(record.grade)
        fees = period.filter(func.lower(func.trim(Fee.grade)).in_(labels)).all()
        if len({fee.learner_id for fee in fees}) != len(fees):
            raise HTTPException(409, "This grade has duplicate fee records for a learner in this term. Review those records before applying a grade fee.")
        roster = db.query(Learner).filter(func.lower(func.trim(Learner.class_name)).in_(labels))
        existing_ids = period.with_entities(Fee.learner_id)
        new_learners = roster.filter(~Learner.id.in_(existing_ids.statement)).all()
        other_fields = ("pta_required", "remedials_required", "welfare_required", "lunch_required")
        for fee in fees:
            other_cents = round((sum(getattr(fee, field) for field in other_fields) + sum(fee.custom_charges.values())) * 100)
            if record.total_cents < other_cents:
                raise HTTPException(422, f"The grade fee must cover the existing fee categories. At least one record needs KES {other_cents / 100:,.2f} before the School charge.")
            fee.school_required = (record.total_cents - other_cents) / 100
            calculate_totals(fee)
        for learner in new_learners:
            fee = Fee(learner_id=learner.id, learner_name=learner.name, grade=record.grade,
                      academic_year=record.academic_year, term=record.term,
                      school_required=record.total_cents / 100, total_required=record.total_cents / 100,
                      total_paid=0, total_balance=record.total_cents / 100)
            db.add(fee)
            fees.append(fee)
        if fees:
            db.add(AdminActivity(actor_username=admin.username, action="grade_term_fee_applied",
                                 entity_type="fee_record", entity_id=record.grade,
                                 description=f"Applied Grade {record.grade} fees for {record.academic_year} Term {record.term} to {len(fees)} learners"))
        db.flush()
        return [FeeRecord.model_validate(fee).model_dump(mode="json") for fee in fees]

    return execute_once(db, admin.id, "fees:grade-term", idempotency_key, record.model_dump(), apply)


# -------------------------------
# CRUD Endpoints
# -------------------------------
@router.post("", response_model=FeeRecord, operation_id="save_fee")
def create_fee(record: FeeCreate, idempotency_key: IdempotencyKey, db: Session = Depends(get_db), _admin=Depends(admin_only)):
    return execute_once(db, _admin.id, "fees:save", idempotency_key, record.model_dump(mode="json"),
                        lambda: FeeRecord.model_validate(save_fee_record(record, db, _admin)).model_dump(mode="json"))


def save_fee_record(record: FeeCreate, db: Session, _admin):
    current_year, current_term = current_academic_period(db=db)
    if "term" not in record.model_fields_set:
        record.term = current_term
    if "academic_year" not in record.model_fields_set:
        record.academic_year = 0 if record.term == 0 else current_year
    require_period(record.academic_year, record.term)
    learner = db.get(Learner, str(record.learner_id))
    if learner is None:
        raise HTTPException(status_code=404, detail="Learner not found")
    new_fee = db.query(Fee).filter(
        Fee.learner_id == learner.id,
        Fee.grade == record.grade,
        Fee.academic_year == record.academic_year,
        Fee.term == record.term,
    ).first()
    values = charge_values(record, db, new_fee)
    values.update(learner_id=learner.id, learner_name=learner.name)
    created = new_fee is None
    if created:
        new_fee = Fee(
            **values,
            pta_fee=0,
            remedials_fee=0,
            welfare_fee=0,
            lunch_fee=0,
            school_fee=0,
        )
        db.add(new_fee)
    else:
        for field, value in values.items():
            setattr(new_fee, field, value)
    calculate_totals(new_fee)
    db.flush()
    db.add(AdminActivity(
        actor_username=_admin.username,
        action="fee_record_created" if created else "fee_record_updated",
        entity_type="fee_record",
        entity_id=str(new_fee.id),
        description="Created a fee record" if created else "Updated a fee record",
    ))
    db.flush()
    return new_fee


@router.get("", response_model=List[FeeRecord], operation_id="list_fees")
def list_fees(
    academic_year: Optional[int] = None,
    term: Optional[int] = None,
    grade: Literal["7", "8", "9"] | None = None,
    db: Session = Depends(get_db),
    _admin=Depends(admin_only),
):
    query = filter_period(db.query(Fee), academic_year, term)
    if grade is not None:
        query = query.filter(func.lower(func.trim(Fee.grade)).in_([grade, f"grade {grade}", f"grade{grade}"]))
    return query.order_by(Fee.academic_year.desc(), Fee.term, Fee.grade, Fee.learner_name).all()


@router.get("/calendar", response_model=AcademicCalendar, operation_id="get_academic_calendar")
def academic_calendar(academic_year: int | None = Query(None, ge=2000, le=2200),
                      db: Session = Depends(get_db), _admin=Depends(admin_only)):
    return calendar_view(db, academic_year or date.today().year)


@router.put("/calendar/{academic_year}", response_model=AcademicCalendar, operation_id="save_academic_calendar")
def save_academic_calendar(academic_year: int, body: CalendarSave, idempotency_key: IdempotencyKey,
                           db: Session = Depends(get_db), _admin=Depends(admin_only)):
    if not 2000 <= academic_year <= 2200:
        raise HTTPException(422, "Academic year must be between 2000 and 2200")
    if any(term.start_date.year != academic_year or term.end_date.year != academic_year for term in body.terms):
        raise HTTPException(422, "All opening and closing dates must belong to the selected academic year")
    def save():
        record = db.get(AcademicCalendarYear, academic_year)
        if body.revision != (record.revision if record else 0):
            raise HTTPException(409, "This calendar changed in another session. Reload the calendar before saving again.")
        terms = []
        for term in body.terms:
            values = term.model_dump(mode="json")
            values["months"] = f"{term.start_date.strftime('%B')} to {term.end_date.strftime('%B')}"
            terms.append(values)
        if record is None:
            record = AcademicCalendarYear(academic_year=academic_year, revision=1, terms=terms)
            db.add(record)
        else:
            record.revision += 1
            record.terms = terms
        db.add(AdminActivity(actor_username=_admin.username, action="academic_calendar_saved",
            entity_type="academic_calendar", entity_id=str(academic_year), description=f"Saved academic calendar for {academic_year}"))
        db.flush()
        return calendar_view(db, academic_year)
    return execute_once(db, _admin.id, "save_academic_calendar", idempotency_key,
                        {"academic_year": academic_year, **body.model_dump(mode="json")}, save)


@router.put("/records/{fee_id}", response_model=FeeRecord)
def update_fee(fee_id: int, record: FeeCreate, idempotency_key: IdempotencyKey,
               db: Session = Depends(get_db), _admin=Depends(admin_only)):
    return execute_once(db, _admin.id, "fees:update", idempotency_key,
                        {"fee_id": fee_id, **record.model_dump(mode="json")},
                        lambda: FeeRecord.model_validate(update_fee_record(fee_id, record, db, _admin)).model_dump(mode="json"))


def update_fee_record(fee_id, record, db, _admin):
    require_period(record.academic_year, record.term)
    fee = db.query(Fee).filter(
        Fee.id == fee_id,
        Fee.learner_id == str(record.learner_id),
        Fee.grade == record.grade,
        Fee.academic_year == record.academic_year,
        Fee.term == record.term,
    ).first()
    if not fee:
        raise HTTPException(status_code=404, detail="Learner not found")

    for field, value in charge_values(record, db, fee).items():
        if field in {"learner_id", "grade"}:
            continue
        setattr(fee, field, value)

    calculate_totals(fee)
    db.add(AdminActivity(
        actor_username=_admin.username,
        action="fee_record_updated",
        entity_type="fee_record",
        entity_id=str(fee.id),
        description="Updated a fee record",
    ))
    db.flush()
    return fee


@router.delete("/records/{fee_id}", response_model=FeeDeleted)
def delete_fee(
    fee_id: int,
    academic_year: Optional[int] = None,
    term: Optional[int] = None,
    db: Session = Depends(get_db),
    _admin=Depends(admin_only),
):
    query = db.query(Fee).filter(Fee.id == fee_id)
    if academic_year is not None:
        query = query.filter(Fee.academic_year == academic_year)
    if term is not None:
        require_term(term)
        query = query.filter(Fee.term == term)
    matches = query.all()
    if not matches:
        raise HTTPException(status_code=404, detail="Learner not found")
    if len(matches) > 1:
        raise HTTPException(status_code=400, detail="Specify academic_year and term to delete one fee record")
    db.add(AdminActivity(
        actor_username=_admin.username,
        action="fee_record_deleted",
        entity_type="fee_record",
        entity_id=str(matches[0].id),
        description="Deleted a fee record",
    ))
    db.query(FeePayment).filter(FeePayment.fee_id == matches[0].id).delete(synchronize_session=False)
    db.delete(matches[0])
    db.commit()
    return {"message": "Fee record deleted"}


# -------------------------------
# Filters
# -------------------------------
@router.get("/grade/{grade}", response_model=List[FeeRecord])
def list_fees_by_grade(
    grade: str,
    academic_year: Optional[int] = None,
    term: Optional[int] = None,
    db: Session = Depends(get_db),
    _admin=Depends(admin_only),
):
    return filter_period(db.query(Fee).filter(Fee.grade == grade), academic_year, term).all()


@router.get("/category/{category}", response_model=List[FeeRecord])
def list_fees_by_category(
    category: str,
    academic_year: Optional[int] = None,
    term: Optional[int] = None,
    db: Session = Depends(get_db),
    _admin=Depends(admin_only),
):
    learners = filter_period(db.query(Fee), academic_year, term).all()
    if not learners:
        raise HTTPException(status_code=404, detail="No learners found")

    category = category.lower()
    if category not in fee_categories(db):
        raise HTTPException(status_code=400, detail="Invalid category")
    return [learner for learner in learners if any(category_amounts(learner, category))]


# -------------------------------
# Summaries
# -------------------------------
@router.get("/summary/all", response_model=FeeSummaryAll)
def fee_summary_all(
    academic_year: Optional[int] = None,
    term: Optional[int] = None,
    db: Session = Depends(get_db),
    _admin=Depends(admin_only),
) -> Dict[str, float]:
    learners = filter_period(db.query(Fee), academic_year, term).all()

    return {
        "total_learners": len(learners),
        "total_required": sum(l.total_required for l in learners),
        "total_paid": sum(l.total_paid for l in learners),
        "total_balance": sum(l.total_balance for l in learners),
    }


@router.get("/summary/grade/{grade}", response_model=FeeGroupSummary, response_model_exclude_none=True)
def fee_summary_by_grade(
    grade: str,
    academic_year: Optional[int] = None,
    term: Optional[int] = None,
    db: Session = Depends(get_db),
    _admin=Depends(admin_only),
) -> Dict[str, float | str]:
    learners = filter_period(db.query(Fee).filter(Fee.grade == grade), academic_year, term).all()

    return {
        "grade": grade,
        "total_required": sum(l.total_required for l in learners),
        "collected": sum(l.total_paid for l in learners),
        "balance": sum(l.total_balance for l in learners),
        "num_learners": len(learners),
    }


@router.get("/summary/category/{category}", response_model=FeeGroupSummary, response_model_exclude_none=True)
def fee_summary_by_category(
    category: str,
    academic_year: Optional[int] = None,
    term: Optional[int] = None,
    db: Session = Depends(get_db),
    _admin=Depends(admin_only),
) -> Dict[str, float | str]:
    learners = filter_period(db.query(Fee), academic_year, term).all()
    category = category.lower()
    if category not in fee_categories(db):
        raise HTTPException(status_code=400, detail="Invalid category")
    amounts = [category_amounts(learner, category) for learner in learners]
    required = sum(required for required, _ in amounts)
    paid = sum(paid for _, paid in amounts)

    return {
        "category": category,
        "total_required": required,
        "collected": paid,
        "balance": required - paid,
        "num_learners": sum(any(pair) for pair in amounts),
    }


@router.get("/records/{fee_id}/payments", response_model=Page[PaymentRecord], operation_id="list_payments")
def list_payments(fee_id: int, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                  db: Session = Depends(get_db), _admin=Depends(admin_only)):
    fee = db.query(Fee).filter(Fee.id == fee_id).first()
    if fee is None:
        raise HTTPException(status_code=404, detail="Fee record not found")
    query = db.query(FeePayment).filter(FeePayment.fee_id == fee_id)
    return {"items": query.order_by(FeePayment.payment_date.is_(None), FeePayment.payment_date, FeePayment.id).offset(offset).limit(limit).all(),
            "total": query.count(), "limit": limit, "offset": offset}


@router.post("/records/{fee_id}/payments", response_model=PaymentRecord, operation_id="record_payment")
def record_payment(
    fee_id: int,
    record: PaymentCreate,
    idempotency_key: IdempotencyKey,
    db: Session = Depends(get_db),
    _admin=Depends(admin_only),
):
    return execute_once(db, _admin.id, "payments:create", idempotency_key,
                        {"fee_id": fee_id, **record.model_dump(mode="json")},
                        lambda: PaymentRecord.model_validate(save_payment(fee_id, record, db, _admin)).model_dump(mode="json"))


def save_payment(fee_id, record, db, _admin):
    fee = db.query(Fee).filter(Fee.id == fee_id).first()
    if fee is None:
        raise HTTPException(status_code=404, detail="Fee record not found")
    category = fee_categories(db).get(record.category)
    if category is None:
        raise HTTPException(422, "Unknown fee category")
    required, previously_paid = category_amounts(fee, record.category)
    if not category.active and required <= previously_paid:
        raise HTTPException(422, "This removed category has no outstanding charge")

    payment = FeePayment(
        fee_id=fee.id,
        category=record.category,
        amount=record.amount,
        payment_date=record.payment_date,
        reference=record.reference,
        note=record.note,
        is_opening_balance=False,
    )
    db.add(payment)
    db.flush()

    paid = db.query(func.coalesce(func.sum(FeePayment.amount), 0.0)).filter(
        FeePayment.fee_id == fee.id,
        FeePayment.category == record.category,
    ).scalar()
    if record.category in BUILTIN_CATEGORIES:
        setattr(fee, f"{record.category}_fee", float(paid or 0.0))
    else:
        fee.custom_paid = {**fee.custom_paid, record.category: float(paid or 0.0)}
    calculate_totals(fee)
    db.add(AdminActivity(
        actor_username=_admin.username,
        action="payment_recorded",
        entity_type="fee_payment",
        entity_id=str(payment.id),
        description="Recorded a fee payment",
    ))
    db.flush()
    return payment


def category_amounts(fee, code):
    if code in BUILTIN_CATEGORIES:
        return getattr(fee, f"{code}_required"), getattr(fee, f"{code}_fee")
    return fee.custom_charges.get(code, 0), fee.custom_paid.get(code, 0)


def render_fee_statement(fee: Fee, payments: List[FeePayment], db: Session) -> Response:
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    _, height = A4
    term_info = next((item for item in term_schedule(db, fee.academic_year) if item["term"] == fee.term), None)
    pdf.setTitle(f"Fee statement - {fee.learner_name} - {fee.academic_year} term {fee.term}")

    def draw_header():
        pdf.setFont("Helvetica-Bold", 16)
        pdf.drawString(45, height - 48, "Student Fee Statement")
        pdf.setFont("Helvetica", 10)
        pdf.drawString(45, height - 70, f"Learner: {fee.learner_name}    Grade: {fee.grade}")
        period = "Legacy / unassigned term" if fee.term == 0 else f"Academic year {fee.academic_year} - Term {fee.term}"
        pdf.drawString(45, height - 87, period)
        if term_info:
            pdf.drawString(45, height - 104, f"{term_info['months']} · {term_info['instruction_weeks']} school weeks")
        pdf.drawString(45, height - 121, f"Statement date: {date.today().isoformat()}")

    def draw_charge_header():
        draw_header()
        top = height - 153
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(45, top, "Category")
        pdf.drawString(255, top, "Required (KES)")
        pdf.drawString(365, top, "Paid (KES)")
        pdf.drawString(465, top, "Balance (KES)")
        return top - 17

    def draw_label(x, y, label, width, size):
        measured = pdf.stringWidth(label, "Helvetica", size)
        pdf.setFont("Helvetica", min(size, size * width / max(1, measured)))
        pdf.drawString(x, y, label)
        pdf.setFont("Helvetica", size)

    y = draw_charge_header()
    categories = fee_categories(db)
    for code, category in categories.items():
        required, paid = category_amounts(fee, code)
        if not category.active and not (required or paid):
            continue
        if y < 65:
            pdf.showPage()
            y = draw_charge_header()
        draw_label(45, y, category.label, 190, 9)
        pdf.drawRightString(335, y, f"{required:.2f}")
        pdf.drawRightString(435, y, f"{paid:.2f}")
        pdf.drawRightString(545, y, f"{required - paid:.2f}")
        y -= 16

    if y < 150:
        pdf.showPage()
        draw_header()
        y = height - 153
    y -= 8
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(45, y, f"Total required: KES {fee.total_required:.2f}")
    pdf.drawString(245, y, f"Total paid: KES {fee.total_paid:.2f}")
    pdf.drawString(425, y, f"Balance: KES {fee.total_balance:.2f}")
    y -= 30
    pdf.setFont("Helvetica-Bold", 12)
    pdf.drawString(45, y, "Payment history")
    y -= 20
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(45, y, "Date")
    pdf.drawString(150, y, "Category")
    pdf.drawRightString(280, y, "Amount (KES)")
    pdf.drawString(300, y, "Reference / note")
    y -= 16
    pdf.setFont("Helvetica", 8)
    if not payments:
        pdf.drawString(45, y, "No payment records for this term.")
    for payment in payments:
        if y < 55:
            pdf.showPage()
            draw_header()
            y = height - 145
            pdf.setFont("Helvetica-Bold", 9)
            pdf.drawString(45, y, "Date")
            pdf.drawString(150, y, "Category")
            pdf.drawRightString(280, y, "Amount (KES)")
            pdf.drawString(300, y, "Reference / note")
            y -= 16
            pdf.setFont("Helvetica", 8)
        payment_date = payment.payment_date.isoformat() if payment.payment_date else "Date unavailable"
        description = payment.note or payment.reference or ("Opening balance" if payment.is_opening_balance else "")
        pdf.drawString(45, y, payment_date)
        label = categories[payment.category].label if payment.category in categories else payment.category.title()
        draw_label(150, y, label, 94, 8)
        pdf.drawRightString(280, y, f"{payment.amount:.2f}")
        pdf.drawString(300, y, str(description)[:42])
        y -= 14

    pdf.save()
    buffer.seek(0)
    return stream_pdf(buffer, "fee_statement.pdf")


@router.get("/records/{fee_id}/statement.pdf", operation_id="download_fee_statement", response_class=Response,
            responses={200: {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}}})
def fee_statement_by_id(fee_id: int, db: Session = Depends(get_db), _admin=Depends(admin_only)):
    fee = db.query(Fee).filter(Fee.id == fee_id).first()
    if fee is None:
        raise HTTPException(status_code=404, detail="Fee record not found")
    payments = db.query(FeePayment).filter(FeePayment.fee_id == fee.id).order_by(
        FeePayment.payment_date.is_(None), FeePayment.payment_date, FeePayment.id
    ).all()
    return render_fee_statement(fee, payments, db)
