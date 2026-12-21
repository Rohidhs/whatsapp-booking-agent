# WhatsApp Booking Agent

**Status: currently working on — demo first, not live with real customers yet.**

Multi-agent WhatsApp receptionist for Dubai salons & clinics — answers
service/price questions, books and reschedules appointments, and sends
reminders, so owners never miss a customer chat.

Stack (target): Python · FastAPI · PostgreSQL · LLM Agents · WhatsApp API

## Day 1 (this code)

A small, local-only booking engine for one fictional demo salon
(`business.json` — all services, prices, staff and hours are demo data):

- `GET /services` — list services with demo prices
- `GET /slots?date=YYYY-MM-DD` — free 30-minute slots per staff member
  (optional `&staff_id=`)
- `POST /bookings` — book an appointment
- `POST /bookings/{id}/reschedule` — move a booking to a new date/time
- `DELETE /bookings/{id}` — cancel a booking
- No double-booking the same staff + slot: a clash returns HTTP 409 with
  the next 3 free slots for that staff member.

PostgreSQL, the receptionist agent and the real WhatsApp API come
later — no money is spent on APIs/hosting until a business says yes
to the demo.

The agent must never invent prices, offers, or medical advice — it only
answers from the business profile in `business.json`. The same engine is
clinic-ready later by swapping the service list and adding a strict
"no medical advice, book a consultation" rule.

## Day 2 (demo chat screen)

- `GET /demo` — WhatsApp-style demo chat (`demo.html`, static, no build):
  tap service → staff → day → free time (from `GET /slots`), type name +
  phone, confirm, and it books via `POST /bookings` and shows the
  confirmation with booking ID. If the slot was just taken (HTTP 409),
  the chat offers the next 3 free slots as tappable options.
- `GET /services` now also returns the `staff` list for the demo.
- Still local/demo only: fictional salon and sample prices clearly
  labelled in the chat, nothing sent to real WhatsApp.

## Day 3 (persistence, owner view, reminders)

- **SQLite persistence** — bookings are stored in `bookings.db` beside
  `main.py` (override with the `BOOKING_DB_PATH` environment variable),
  so they survive restarts. Double-booking checks read from the DB.
- `GET /owner` — simple owner bookings page: HTML table of all bookings
  (ID, date, time, customer, phone, service, staff, price, status).
  Demo only, no login yet. `GET /owner/bookings` is the same list as JSON.
- `GET /bookings/{id}/reminder` — generates the WhatsApp reminder text
  for a booking (`reminder_message()` in `main.py`): customer, service,
  staff, date/time, area, price and booking ID. **Generated only —
  nothing is sent** (`"sent": false`); real sending waits for the
  WhatsApp API and a business saying yes.

## Run it

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn main:app --reload   # demo chat: http://127.0.0.1:8000/demo
                                      # owner:     http://127.0.0.1:8000/owner
                                      # API docs:  http://127.0.0.1:8000/docs
```

## Test it

```bash
.venv/bin/pip install httpx   # needed by FastAPI's TestClient
.venv/bin/python test_app.py
```

Covers: book, double-book attempt (blocked, next 3 free slots returned),
reschedule, cancel, demo page, owner page/JSON, reminder text, and
SQLite persistence across a simulated restart (tests use a throwaway
temp DB, never the real `bookings.db`).
