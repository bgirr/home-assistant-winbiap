"""Dynamic dashboard templates with synthetic data only."""

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as S

from jinja2 import Environment

cards = json.loads(
    (Path(__file__).parents[1] / "docs/examples/buecherei.json").read_text()
)["sections"][0]["cards"]


def render(card, states):
    return (
        Environment()
        .from_string(card["content"])
        .render(
            integration_entities=lambda _: [],
            expand=lambda _: states,
            as_datetime=datetime.fromisoformat,
            now=lambda: datetime(2030, 1, 1),
        )
    )


def source(key, records):
    return S(state=str(len(records)), attributes=S(**{key: records}))


def test_feature_dashboard_templates():
    r = {
        "id": "synthetic",
        "title": "Test <Buch>",
        "author": "Autor & Test",
        "status": "Abholbereit",
        "ready_for_pickup": True,
        "pickup_deadline": "2030-01-02",
    }
    assert "Keine Vorbestellungen" in render(cards[1], [source("reservations", [])])
    out = render(cards[1], [source("reservations", [r])])
    assert "1 abholbereit" in out and "02.01.2030" in out and "Test &lt;Buch&gt;" in out
    for n in (1, 2, 0):
        out = render(cards[3], [source("wishlist", [r] * n)])
        assert out.count("<tr>") == n
    assert "nicht verfügbar" in render(cards[3], [])
    for amount, label in [
        ("0", "ausgeglichen"),
        ("2.50", "Offene Gebühren"),
        ("-1.25", "Guthaben"),
    ]:
        assert label in render(
            cards[2], [S(state=amount, attributes=S(account_section="fees"))]
        )


def test_loan_renewal_labels():
    from types import SimpleNamespace

    template = Environment().from_string(cards[0]["content"])
    for value, label in [
        (True, "✓ Verlängerbar"),
        (False, "✕ Nicht verlängerbar"),
        (None, "Verlängerbarkeit unbekannt"),
    ]:
        loan = {
            "id": "test",
            "title": "Test",
            "author": None,
            "due_date": "2030-01-02",
            "renewable": value,
        }
        state = SimpleNamespace(
            entity_id="sensor.test", state="1", attributes=SimpleNamespace(loans=[loan])
        )
        text = template.render(
            integration_entities=lambda _: [],
            expand=lambda _, state=state: [state],
            now=lambda: datetime(2030, 1, 1),
            as_datetime=lambda v, default=None: datetime.fromisoformat(v),
        )
        assert label in text


def test_return_banner_upcoming_missed_and_unavailable():
    from zoneinfo import ZoneInfo

    loan = {
        "id": "test",
        "title": "Test",
        "author": None,
        "due_date": "2030-01-02",
        "renewable": False,
    }
    loans = S(entity_id="sensor.loans", state="1", attributes=S(loans=[loan]))
    planning = S(
        entity_id="sensor.return",
        state="2030-01-01T17:00:00+00:00",
        attributes=S(
            account_section="return_deadline",
            status="upcoming",
            opening_windows=[["10:00", "12:00"], ["14:00", "18:00"]],
            due_date="2030-01-02",
            affected_count=1,
        ),
    )

    def render_banner(states):
        return (
            Environment()
            .from_string(cards[0]["content"])
            .render(
                integration_entities=lambda _: [],
                expand=lambda _: states,
                now=lambda: datetime(2030, 1, 1),
                as_datetime=lambda v, default=None: datetime.fromisoformat(v),
                as_local=lambda dt: dt.astimezone(ZoneInfo("Europe/Berlin")),
            )
        )

    text = render_banner([loans, planning])
    assert "Spätestens Dienstag, 01.01.2030, bis 18:00 Uhr zurückgeben" in text
    assert "10:00\u201312:00 und 14:00\u201318:00 Uhr" in text
    planning.attributes.status = "missed"
    assert "Rückgabemöglichkeit verstrichen" in render_banner([loans, planning])
    assert "derzeit nicht berechenbar" in render_banner([loans])
    loans.attributes.loans = []
    assert "Spätestens" not in render_banner([loans, planning])


def test_cached_books_and_last_update_warning():
    from zoneinfo import ZoneInfo

    loan = {
        "id": "book",
        "title": "Stored book",
        "author": None,
        "due_date": "2030-01-02",
        "renewable": False,
    }
    state = S(
        entity_id="sensor.loans",
        state="1",
        attributes=S(
            loans=[loan],
            data_stale=True,
            last_known_update="2029-12-31T18:15:00+00:00",
            refresh_error="browser_verification_required",
        ),
    )
    text = (
        Environment()
        .from_string(cards[0]["content"])
        .render(
            integration_entities=lambda _: [],
            expand=lambda _: [state],
            now=lambda: datetime(2030, 1, 1),
            as_datetime=lambda v, default=None: datetime.fromisoformat(v),
            as_local=lambda v: v.astimezone(ZoneInfo("Europe/Berlin")),
        )
    )
    assert "Stored book" in text and "Noch 1 Tage" not in text
    assert "Gespeicherter Datenstand" in text and "31.12.2029 um 19:15" in text
    assert "Browserprüfung" in text
    assert "<strong>1</strong><span>Ausgeliehen" in text


def test_opening_hours_dashboard_unknown_days_stale_and_manual():
    hours = S(
        name="Library <A>",
        state="cached_schedule",
        attributes=S(
            account_section="opening_hours",
            weekly={"Mo": (("10:00", "18:00"),), "So": None},
            data_stale=True,
            manual=False,
            source="https://example.org/hours",
            fetched_at="2030-01-01T00:00:00+00:00",
            timezone="Europe/Berlin",
            exceptions={},
        ),
    )
    out = render(cards[4], [hours])
    assert "Library &lt;A&gt;" in out and "unbekannt" in out
    assert "Gespeicherte Öffnungszeiten" in out and "https://example.org/hours" in out
    hours.attributes.manual = True
    out = render(cards[4], [hours])
    assert "Manuell gepflegter Wochenplan" in out
    hours.state = "unavailable"
    assert "Öffnungszeiten nicht verfügbar" in render(cards[4], [hours])


def test_renewal_notice_does_not_change_dashboard_or_deadline():
    from datetime import UTC, date

    from custom_components.winbiap.api import parse_loans
    from custom_components.winbiap.opening_hours import OpeningHours
    from custom_components.winbiap.return_planning import calculate_return_plan

    now = datetime(2026, 12, 26, 18, tzinfo=UTC)
    html = ""
    for count, label, due in [(1, "nicht ", "09.01.2027"), (8, "", "11.01.2027")]:
        html += f"<h3>Diese Medien können Sie {label}verlängern</h3><table><thead><tr><th>Titel</th><th>Leihfrist</th></tr></thead><tbody>"
        for i in range(count):
            html += f'<tr class="toggleDetails"><td>Test {count}-{i}</td><td>{due}</td></tr>'
            html += '<tr class="rowDetails"><td colspan="2"><table><tr><td><strong>Noch mögliche Verlängerungen:</strong> 27.12.2026</td></tr></table></td></tr>'
        html += "</tbody></table>"
    loans = parse_loans(html, "https://example.org/demo/")
    assert len(loans) == 9
    assert [loan.renewable for loan in loans] == [False] + [True] * 8
    hours = OpeningHours(((),) * 5 + ((("10:00", "13:00"),), ()), (), now)
    plan = calculate_return_plan(loans, hours, now)
    assert plan.due_date == date(2027, 1, 9) and plan.deadline.hour == 13
    rows = [
        dict(
            id=loan.item_id,
            title=loan.title,
            due_date=loan.due_date.isoformat(),
            author=None,
            renewable=loan.renewable,
        )
        for loan in loans
    ]
    state = S(entity_id="sensor.test", state="9", attributes=S(loans=rows))
    text = (
        Environment()
        .from_string(cards[0]["content"])
        .render(
            integration_entities=lambda _: [],
            expand=lambda _: [state],
            now=lambda: now,
            as_datetime=lambda v, default=None: datetime.fromisoformat(v),
        )
    )
    assert "Nächste Fälligkeit: 09.01.2027" in text
    assert "<strong>0</strong><span>In 7 Tagen fällig" in text
    assert "Morgen fällig" not in text
