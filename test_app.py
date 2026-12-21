"""Tests: book, double-book, reschedule, cancel, demo page, owner list,
reminder text, and SQLite persistence across a simulated restart.
Run: .venv/bin/python test_app.py   (also pytest-compatible)"""
import importlib
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path

# Use a throwaway DB so tests never touch real demo bookings.
_TMP = tempfile.mkdtemp(prefix="booking-agent-test-")
os.environ["BOOKING_DB_PATH"] = str(Path(_TMP) / "test-bookings.db")

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402

client = TestClient(main.app)
DAY = (date.today() + timedelta(days=7)).isoformat()
NEXT_DAY = (date.today() + timedelta(days=8)).isoformat()


def book(time="10:00", staff="ahmed", day=DAY):
    return client.post("/bookings", json={
        "customer_name": "Test Customer", "phone": "+971500000000",
        "service_id": "haircut", "staff_id": staff, "date": day, "time": time})


def test_services_and_slots():
    r = client.get("/services")
    assert r.status_code == 200 and len(r.json()["services"]) == 6
    r = client.get("/slots", params={"date": DAY})
    assert r.status_code == 200
    assert "10:00" in r.json()["free_slots"]["ahmed"]
    print("PASS services + slots")


def test_book_double_book_reschedule_cancel():
    # 1. Book
    r = book()
    assert r.status_code == 201, r.text
    booking_id = r.json()["id"]
    assert r.json()["status"] == "confirmed"
    print(f"PASS book -> {booking_id} {DAY} 10:00 ahmed")

    # Slot now gone for ahmed, still free for sara
    free = client.get("/slots", params={"date": DAY}).json()["free_slots"]
    assert "10:00" not in free["ahmed"] and "10:00" in free["sara"]

    # 2. Double-book attempt: blocked, next 3 free slots returned
    r = book()
    assert r.status_code == 409, r.text
    nxt = r.json()["detail"]["next_free_slots"]
    assert len(nxt) == 3 and nxt[0]["time"] == "10:30", nxt
    print(f"PASS double-book blocked, next 3 free: {[s['time'] for s in nxt]}")

    # 3. Reschedule to next day 11:00; old slot frees up
    r = client.post(f"/bookings/{booking_id}/reschedule",
                    json={"date": NEXT_DAY, "time": "11:00"})
    assert r.status_code == 200 and r.json()["date"] == NEXT_DAY, r.text
    free = client.get("/slots", params={"date": DAY}).json()["free_slots"]
    assert "10:00" in free["ahmed"]
    print(f"PASS reschedule -> {NEXT_DAY} 11:00, old slot free again")

    # 4. Cancel; slot frees up, second cancel is 404
    r = client.delete(f"/bookings/{booking_id}")
    assert r.status_code == 200 and r.json()["status"] == "cancelled", r.text
    free = client.get("/slots", params={"date": NEXT_DAY}).json()["free_slots"]
    assert "11:00" in free["ahmed"]
    assert client.delete(f"/bookings/{booking_id}").status_code == 404
    print("PASS cancel -> slot free again, repeat cancel 404")


def test_demo_page():
    r = client.get("/demo")
    assert r.status_code == 200, r.text
    assert "text/html" in r.headers["content-type"]
    assert "/bookings" in r.text and "/slots" in r.text  # chat calls the API
    # demo needs staff list from /services
    staff = client.get("/services").json()["staff"]
    assert {s["id"] for s in staff} == {"ahmed", "sara"}
    print("PASS demo page served at /demo, staff list in /services")


def test_owner_and_reminder():
    r = book(time="12:00", staff="sara")
    assert r.status_code == 201, r.text
    booking_id = r.json()["id"]

    # Owner JSON list contains the booking
    bookings = client.get("/owner/bookings").json()["bookings"]
    assert any(b["id"] == booking_id and b["status"] == "confirmed"
               for b in bookings), bookings

    # Owner HTML page renders a table with the booking
    r = client.get("/owner")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert booking_id in r.text and "Test Customer" in r.text
    assert "<table" in r.text
    print("PASS owner page + JSON list show booking")

    # Reminder text generated, not sent
    r = client.get(f"/bookings/{booking_id}/reminder")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["sent"] is False and data["phone"] == "+971500000000"
    msg = data["message"]
    for needle in ("Test Customer", "Haircut", "Sara", "AED 35", booking_id):
        assert needle in msg, msg
    # Function form agrees with endpoint
    assert main.reminder_message(main._get_booking(booking_id)) == msg
    assert client.get("/bookings/nope/reminder").status_code == 404
    print(f"PASS reminder generated (not sent): {msg[:80]}...")


def test_persistence_across_restart():
    r = book(time="14:00", staff="ahmed")
    assert r.status_code == 201, r.text
    booking_id = r.json()["id"]
    assert Path(os.environ["BOOKING_DB_PATH"]).exists()

    # Simulate a restart: reload the module against the same DB file.
    reloaded = importlib.reload(main)
    fresh = TestClient(reloaded.app)

    bookings = fresh.get("/owner/bookings").json()["bookings"]
    assert any(b["id"] == booking_id for b in bookings), bookings
    free = fresh.get("/slots", params={"date": DAY}).json()["free_slots"]
    assert "14:00" not in free["ahmed"], free
    # Double-booking still blocked after restart
    r = fresh.post("/bookings", json={
        "customer_name": "Late", "phone": "+971500000001",
        "service_id": "haircut", "staff_id": "ahmed",
        "date": DAY, "time": "14:00"})
    assert r.status_code == 409, r.text
    print(f"PASS persistence: booking {booking_id} survives restart, "
          "slot stays blocked")


if __name__ == "__main__":
    test_services_and_slots()
    test_demo_page()
    test_book_double_book_reschedule_cancel()
    test_owner_and_reminder()
    test_persistence_across_restart()
    print("ALL TESTS PASSED")
