"""GET / and GET /projected - dashboard.py's read-only view-model assembly."""

import json
import re


def _extract_chart_data(html):
    """Pull the inline `const chartData = {...};` JSON blob out of a rendered template."""
    m = re.search(r"const chartData = (\{.*?\});", html)
    assert m, "expected `const chartData = {...};` in the rendered page"
    return json.loads(m.group(1))


def test_index_renders_with_zero_snapshots(client):
    resp = client.get("/")
    assert resp.status_code == 200


def test_index_renders_with_data(client, db_conn):
    db_conn.execute("INSERT INTO monthly_snapshots (date, net_worth, checking) VALUES ('2024-01-31', 500.0, 500.0)")
    db_conn.execute("INSERT INTO monthly_snapshots (date, net_worth, checking) VALUES ('2024-02-29', 600.0, 600.0)")
    db_conn.commit()

    resp = client.get("/")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    chart_data = _extract_chart_data(html)
    assert chart_data["dates"] == ["2024-01", "2024-02"]
    assert chart_data["net_worths"] == [500.0, 600.0]


def test_projected_contract_with_zero_snapshots(client):
    resp = client.get("/projected")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    chart_data = _extract_chart_data(html)
    assert chart_data == {"dates": [], "net_worths": [], "last_date": None}
    assert "No historical data yet" in html


def test_projected_contract_with_data(client, db_conn):
    db_conn.execute("INSERT INTO monthly_snapshots (date, net_worth, checking) VALUES ('2024-01-31', 500.0, 500.0)")
    db_conn.commit()

    resp = client.get("/projected")
    chart_data = _extract_chart_data(resp.get_data(as_text=True))
    assert chart_data["dates"] == ["2024-01"]
    assert chart_data["net_worths"] == [500.0]
    assert chart_data["last_date"] == "2024-01-31"
