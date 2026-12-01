"""Tap items ("Deduct when I tap"): no schedule, nothing reserved, each tap on Spent records one expense today."""
import asyncio

from bson import ObjectId

MILK = {"name": "Milk", "amount_paise": 3700, "category": "food", "deduction_mode": "manual"}


def safe(client, h):
    return client.get("/api/analytics/safe-to-spend", headers=h).json()


def make(client, h, **extra):
    res = client.post("/api/routines", json={**MILK, **extra}, headers=h)
    assert res.status_code == 201, res.text
    return res.json()


def test_tap_item_has_no_schedule_and_reserves_nothing(client, budget_user):
    h = budget_user["headers"]
    item = make(client, h, frequency="daily", weekday=3, end_date="2026-11-30")  # schedule fields are ignored
    assert item["frequency"] is None and item["weekday"] is None and item["end_date"] is None
    assert client.get("/api/occurrences", headers=h).json() == []
    s = safe(client, h)
    assert s["reserved_upcoming_paise"] == 0 and s["actual_expenses_paise"] == 0


def test_each_tap_records_one_expense_today(client, budget_user):
    h = budget_user["headers"]
    item = make(client, h)
    before = safe(client, h)
    first = client.post(f"/api/routines/{item['id']}/spend", headers=h)
    second = client.post(f"/api/routines/{item['id']}/spend", headers=h)
    assert first.status_code == second.status_code == 201
    a, b = first.json(), second.json()
    assert a["id"] != b["id"]
    assert (a["date"], a["amount_paise"], a["description"], a["category"], a["source"]) == ("2026-11-15", 3700, "Milk", "food", "routine")
    after = safe(client, h)
    assert after["actual_expenses_paise"] == 2 * 3700
    assert after["remaining_budget_paise"] == before["remaining_budget_paise"] - 2 * 3700
    assert after["spent_today_unplanned_paise"] == 2 * 3700  # lowers today's safe-to-spend right away


def test_one_off_amount_does_not_change_saved_price(client, budget_user):
    h = budget_user["headers"]
    item = make(client, h)
    exp = client.post(f"/api/routines/{item['id']}/spend", json={"amount_paise": 4200}, headers=h).json()
    assert exp["amount_paise"] == 4200
    assert client.get(f"/api/routines/{item['id']}", headers=h).json()["amount_paise"] == 3700


def test_edit_saved_price_applies_to_next_tap(client, budget_user):
    h = budget_user["headers"]
    item = make(client, h)
    res = client.put(f"/api/routines/{item['id']}", json={**MILK, "amount_paise": 4000}, headers=h)
    assert res.status_code == 200 and res.json()["amount_paise"] == 4000
    assert client.post(f"/api/routines/{item['id']}/spend", headers=h).json()["amount_paise"] == 4000


def test_undo_by_deleting_the_expense(client, budget_user):
    h = budget_user["headers"]
    item = make(client, h)
    exp = client.post(f"/api/routines/{item['id']}/spend", headers=h).json()
    assert client.delete(f"/api/expenses/{exp['id']}", headers=h).status_code == 204
    assert safe(client, h)["actual_expenses_paise"] == 0


def test_spend_rejected_for_auto_paused_or_other_users_items(client, budget_user, other_user):
    h = budget_user["headers"]
    rent = client.post("/api/routines", json={"name": "Rent", "amount_paise": 400000, "category": "rent", "frequency": "monthly",
                                              "day_of_month": 28, "deduction_mode": "auto"}, headers=h).json()
    assert client.post(f"/api/routines/{rent['id']}/spend", headers=h).status_code == 409
    item = make(client, h)
    client.post(f"/api/routines/{item['id']}/pause", headers=h)
    assert client.post(f"/api/routines/{item['id']}/spend", headers=h).status_code == 409
    client.post(f"/api/routines/{item['id']}/resume", headers=h)
    assert client.post(f"/api/routines/{item['id']}/spend", headers=other_user["headers"]).status_code == 404
    assert client.post(f"/api/routines/{item['id']}/spend", json={"amount_paise": 0}, headers=h).status_code == 422


def test_old_scheduled_tap_items_stop_reserving_money(client, budget_user, db):
    """Tap items created before this change had daily plans; those must no longer hold money back."""
    h = budget_user["headers"]
    uid = ObjectId(budget_user["id"])
    rule_id = asyncio.run(db.recurring_rules.insert_one({
        "user_id": uid, "name": "Tea", "amount_paise": 3000, "category": "food", "frequency": "daily",
        "weekday": None, "day_of_month": None, "start_date": "2026-11-01", "end_date": None, "payment_method": "upi",
        "deduction_mode": "manual", "active": True})).inserted_id
    asyncio.run(db.planned_occurrences.insert_many([
        {"user_id": uid, "rule_id": rule_id, "name": "Tea", "amount_paise": 3000, "category": "food", "payment_method": "upi",
         "original_date": d, "scheduled_date": d, "rescheduled": False, "status": "planned"}
        for d in ("2026-11-15", "2026-11-16", "2026-11-17")]))
    assert safe(client, h)["reserved_upcoming_paise"] == 0
    assert client.get("/api/occurrences", headers=h).json() == []


def test_switching_auto_item_to_tap_removes_its_plans(client, budget_user):
    h = budget_user["headers"]
    sub = client.post("/api/routines", json={"name": "Gym", "amount_paise": 50000, "category": "personal_care",
                                             "frequency": "monthly", "day_of_month": 25, "deduction_mode": "auto"}, headers=h).json()
    assert safe(client, h)["reserved_upcoming_paise"] == 50000
    client.put(f"/api/routines/{sub['id']}", json={"name": "Gym", "amount_paise": 50000, "category": "personal_care",
                                                   "deduction_mode": "manual"}, headers=h)
    assert safe(client, h)["reserved_upcoming_paise"] == 0
