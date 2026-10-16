import io

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from arsenale.registry import SAMPLE_SUPPLIERS, load_registry
from arsenale.web.app import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("ARSENALE_PASSWORD", raising=False)
    return TestClient(create_app(db_url=f"sqlite:///{tmp_path / 'test.db'}", registry=load_registry(SAMPLE_SUPPLIERS)))


def xlsx(rows):
    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_index(client):
    r = client.get("/")
    assert r.status_code == 200 and "Run the audit" in r.text


def test_sample_flow(client):
    r = client.post("/audits/sample", data={"margin": "3"}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get(r.headers["location"])
    assert page.status_code == 200
    assert "Fails" in page.text and "Fastest route" in page.text and "Questions for the client" in page.text
    rep = client.get(r.headers["location"] + "/report.xlsx")
    assert rep.status_code == 200 and rep.content[:2] == b"PK"
    assert client.get(r.headers["location"] + ".json").json()["result"]["status"] == "fail"
    assert "UAV ground control station" in client.get("/").text


def test_upload_and_bad_file(client):
    good = xlsx([["Description", "Unit cost", "Country of origin"], ["Frame", 1000, "Italy"]])
    r = client.post("/audits", files={"file": ("bom.xlsx", good)}, data={"product": "Frame kit"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert "Passes" in client.get(r.headers["location"]).text
    bad = client.post("/audits", files={"file": ("bom.xlsx", xlsx([["a", "b"], [1, 2]]))})
    assert bad.status_code == 422 and "No header row" in bad.text


def test_file_content_cannot_inject_script(client):
    evil = xlsx([["Description", "Unit cost"], ["</script><script>alert(1)</script>", 10]])
    r = client.post("/audits", files={"file": ("bom.xlsx", evil)}, follow_redirects=False)
    page = client.get(r.headers["location"]).text
    assert "<script>alert(1)</script>" not in page


def test_basic_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("ARSENALE_PASSWORD", "s3cret")
    c = TestClient(create_app(db_url=f"sqlite:///{tmp_path / 'a.db'}"))
    assert c.get("/").status_code == 401
    assert c.get("/", auth=("arsenale", "s3cret")).status_code == 200
