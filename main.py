"""WhatsApp Booking Agent (demo, local only).

SQLite-backed booking engine; business profile loaded from business.json
(demo data). Rule that matters: no double-booking the same staff + slot —
a clash returns HTTP 409 with the next 3 free slots for that staff member.

Bookings persist in SQLite (default: bookings.db beside this file;
override with the BOOKING_DB_PATH environment variable), so they survive
restarts. No real WhatsApp messages are sent — reminders are generated
as text only.
"""
import html
import json
import os
import sqlite3
import uuid
from datetime import date as date_cls, datetime, time, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

BASE_DIR = Path(__file__).parent
BUSINESS = json.loads((BASE_DIR / "business.json").read_text())
SLOT = timedelta(minutes=BUSINESS["slot_minutes"])
SERVICES = {s["id"]: s for s in BUSINESS["services"]}
STAFF = {s["id"]: s for s in BUSINESS["staff"]}
DB_PATH = Path(os.environ.get("BOOKING_DB_PATH", BASE_DIR / "bookings.db"))

app = FastAPI(title="WhatsApp Booking Agent (demo)")


# --- SQLite storage -------------------------------------------------------

_COLUMNS = ("id", "customer_name", "phone", "service_id", "service_name",
            "price_aed", "staff_id", "date", "time", "duration_minutes",
            "status", "start_iso", "end_iso")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bookings (
                id TEXT PRIMARY KEY,
                customer_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                service_id TEXT NOT NULL,
                service_name TEXT NOT NULL,
                price_aed REAL NOT NULL,
                staff_id TEXT NOT NULL,
                date TEXT NOT NULL,
                time TEXT NOT NULL,
                duration_minutes INTEGER NOT NULL,
                status TEXT NOT NULL,
                start_iso TEXT NOT NULL,
                end_iso TEXT NOT NULL
            )""")


def _row_to_booking(row: sqlite3.Row) -> dict:
    b = {k: row[k] for k in _COLUMNS if k not in ("start_iso", "end_iso")}
    if float(b["price_aed"]).is_integer():
        b["price_aed"] = int(b["price_aed"])
    b["_start"] = datetime.fromisoformat(row["start_iso"])
    b["_end"] = datetime.fromisoformat(row["end_iso"])
    return b


def _all_bookings() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM bookings ORDER BY date, time, id").fetchall()
    return [_row_to_booking(r) for r in rows]


def _get_booking(booking_id: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM bookings WHERE id = ?",
                           (booking_id,)).fetchone()
    return _row_to_booking(row) if row else None


def _insert_booking(b: dict) -> None:
    with _connect() as conn:
        conn.execute(
            f"INSERT INTO bookings ({', '.join(_COLUMNS)}) "
            f"VALUES ({', '.join('?' * len(_COLUMNS))})",
            [b["id"], b["customer_name"], b["phone"], b["service_id"],
             b["service_name"], b["price_aed"], b["staff_id"], b["date"],
             b["time"], b["duration_minutes"], b["status"],
             b["_start"].isoformat(), b["_end"].isoformat()])


def _update_booking(b: dict) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE bookings SET date = ?, time = ?, status = ?, "
            "start_iso = ?, end_iso = ? WHERE id = ?",
            (b["date"], b["time"], b["status"],
             b["_start"].isoformat(), b["_end"].isoformat(), b["id"]))


init_db()


class BookingIn(BaseModel):
    customer_name: str
    phone: str
    service_id: str
    staff_id: str
    date: str  # YYYY-MM-DD
    time: str  # HH:MM, 30-min aligned


class RescheduleIn(BaseModel):
    date: str
    time: str


def _parse(date_str: str, time_str: str) -> datetime:
    try:
        return datetime.combine(date_cls.fromisoformat(date_str),
                                time.fromisoformat(time_str))
    except ValueError:
        raise HTTPException(422, "date must be YYYY-MM-DD and time HH:MM")


def _day_bounds(d: date_cls) -> tuple[datetime, datetime]:
    hours = BUSINESS["opening_hours"][d.strftime("%A").lower()]
    return (datetime.combine(d, time.fromisoformat(hours["open"])),
            datetime.combine(d, time.fromisoformat(hours["close"])))


def _validate_start(start: datetime, duration: timedelta) -> None:
    if start.minute % BUSINESS["slot_minutes"] or start.second:
        raise HTTPException(422, f"time must align to {BUSINESS['slot_minutes']}-minute slots")
    open_at, close_at = _day_bounds(start.date())
    if start < open_at or start + duration > close_at:
        raise HTTPException(422, "outside opening hours for that service duration")


def _clashes(staff_id: str, start: datetime, duration: timedelta,
             exclude_id: str | None = None) -> bool:
    end = start + duration
    return any(
        b["staff_id"] == staff_id and b["status"] == "confirmed"
        and b["id"] != exclude_id
        and start < b["_end"] and b["_start"] < end
        for b in _all_bookings())


def _next_free(staff_id: str, after: datetime, duration: timedelta,
               count: int = 3, exclude_id: str | None = None) -> list[dict]:
    out, cursor = [], after + SLOT
    for _ in range(7 * 48):  # scan up to a week of slots
        if len(out) == count:
            break
        open_at, close_at = _day_bounds(cursor.date())
        if cursor < open_at:
            cursor = open_at
        if cursor + duration > close_at:
            cursor = _day_bounds(cursor.date() + timedelta(days=1))[0]
            continue
        if not _clashes(staff_id, cursor, duration, exclude_id):
            out.append({"date": cursor.date().isoformat(),
                        "time": cursor.strftime("%H:%M"), "staff_id": staff_id})
        cursor += SLOT
    return out


def _public(b: dict) -> dict:
    return {k: v for k, v in b.items() if not k.startswith("_")}


def _conflict(staff_id: str, start: datetime, duration: timedelta,
              exclude_id: str | None = None):
    raise HTTPException(409, {
        "message": "That staff member is already booked at that time.",
        "next_free_slots": _next_free(staff_id, start, duration,
                                      exclude_id=exclude_id)})


def reminder_message(booking: dict) -> str:
    """WhatsApp reminder text for a booking. Generated only — never sent."""
    staff_name = STAFF.get(booking["staff_id"], {}).get(
        "name", booking["staff_id"])
    when = datetime.combine(date_cls.fromisoformat(booking["date"]),
                            time.fromisoformat(booking["time"]))
    return (
        f"Hi {booking['customer_name']}! 👋 Reminder from "
        f"{BUSINESS['name']}: your {booking['service_name']} with "
        f"{staff_name} is on {when.strftime('%A %d %B %Y')} at "
        f"{when.strftime('%I:%M %p').lstrip('0')} "
        f"({BUSINESS['area']}). Price: AED {booking['price_aed']}. "
        f"Booking ID: {booking['id']}. "
        f"Reply here if you need to reschedule or cancel. See you soon!")


@app.get("/")
def health():
    return {"status": "ok", "business": BUSINESS["name"], "demo_data": True}


@app.get("/demo")
def demo():
    """WhatsApp-style demo chat screen (static page, calls this API)."""
    return FileResponse(BASE_DIR / "demo.html", media_type="text/html")


@app.get("/services")
def services():
    return {"business": BUSINESS["name"], "currency": BUSINESS["currency"],
            "demo_data": True, "services": BUSINESS["services"],
            "staff": BUSINESS["staff"]}


@app.get("/slots")
def slots(date: str, staff_id: str | None = None):
    try:
        d = date_cls.fromisoformat(date)
    except ValueError:
        raise HTTPException(422, "date must be YYYY-MM-DD")
    if staff_id and staff_id not in STAFF:
        raise HTTPException(404, "unknown staff_id")
    open_at, close_at = _day_bounds(d)
    result = {}
    for sid in ([staff_id] if staff_id else STAFF):
        free, cursor = [], open_at
        while cursor + SLOT <= close_at:
            if not _clashes(sid, cursor, SLOT):
                free.append(cursor.strftime("%H:%M"))
            cursor += SLOT
        result[sid] = free
    return {"date": date, "slot_minutes": BUSINESS["slot_minutes"],
            "free_slots": result}


@app.post("/bookings", status_code=201)
def create_booking(body: BookingIn):
    if body.service_id not in SERVICES:
        raise HTTPException(404, "unknown service_id")
    if body.staff_id not in STAFF:
        raise HTTPException(404, "unknown staff_id")
    service = SERVICES[body.service_id]
    duration = timedelta(minutes=service["duration_minutes"])
    start = _parse(body.date, body.time)
    _validate_start(start, duration)
    if _clashes(body.staff_id, start, duration):
        _conflict(body.staff_id, start, duration)
    booking = {
        "id": uuid.uuid4().hex[:8], "customer_name": body.customer_name,
        "phone": body.phone, "service_id": body.service_id,
        "service_name": service["name"], "price_aed": service["price_aed"],
        "staff_id": body.staff_id, "date": body.date, "time": body.time,
        "duration_minutes": service["duration_minutes"], "status": "confirmed",
        "_start": start, "_end": start + duration}
    _insert_booking(booking)
    return _public(booking)


@app.post("/bookings/{booking_id}/reschedule")
def reschedule(booking_id: str, body: RescheduleIn):
    booking = _get_booking(booking_id)
    if not booking or booking["status"] != "confirmed":
        raise HTTPException(404, "confirmed booking not found")
    duration = timedelta(minutes=booking["duration_minutes"])
    start = _parse(body.date, body.time)
    _validate_start(start, duration)
    if _clashes(booking["staff_id"], start, duration, exclude_id=booking_id):
        _conflict(booking["staff_id"], start, duration, exclude_id=booking_id)
    booking.update(date=body.date, time=body.time,
                   _start=start, _end=start + duration)
    _update_booking(booking)
    return _public(booking)


@app.delete("/bookings/{booking_id}")
def cancel(booking_id: str):
    booking = _get_booking(booking_id)
    if not booking or booking["status"] != "confirmed":
        raise HTTPException(404, "confirmed booking not found")
    booking["status"] = "cancelled"
    _update_booking(booking)
    return _public(booking)


@app.get("/bookings/{booking_id}/reminder")
def booking_reminder(booking_id: str):
    """Reminder text for one booking. Demo only — nothing is sent."""
    booking = _get_booking(booking_id)
    if not booking:
        raise HTTPException(404, "booking not found")
    return {"booking_id": booking["id"], "phone": booking["phone"],
            "status": booking["status"], "sent": False,
            "message": reminder_message(booking)}


@app.get("/owner/bookings")
def owner_bookings_json():
    """All bookings as JSON for the owner (demo, no auth)."""
    return {"business": BUSINESS["name"], "demo_data": True,
            "bookings": [_public(b) for b in _all_bookings()]}


@app.get("/owner", response_class=HTMLResponse)
def owner_page():
    """Simple owner bookings list (demo, no auth)."""
    rows = []
    for b in _all_bookings():
        staff_name = STAFF.get(b["staff_id"], {}).get("name", b["staff_id"])
        cells = [b["id"], b["date"], b["time"], b["customer_name"],
                 b["phone"], b["service_name"], staff_name,
                 f"AED {b['price_aed']}", b["status"]]
        rows.append("<tr>" + "".join(
            f"<td>{html.escape(str(c))}</td>" for c in cells) + "</tr>")
    body = "\n".join(rows) or (
        '<tr><td colspan="9">No bookings yet.</td></tr>')
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Owner bookings — {html.escape(BUSINESS['name'])}</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem}}
table{{border-collapse:collapse}}th,td{{border:1px solid #ccc;
padding:.4rem .6rem;text-align:left}}th{{background:#f0f0f0}}</style>
</head><body>
<h1>Bookings — {html.escape(BUSINESS['name'])}</h1>
<p>Demo owner view (no login). Data persists in SQLite.</p>
<table><thead><tr><th>ID</th><th>Date</th><th>Time</th><th>Customer</th>
<th>Phone</th><th>Service</th><th>Staff</th><th>Price</th><th>Status</th>
</tr></thead><tbody>
{body}
</tbody></table>
</body></html>"""
