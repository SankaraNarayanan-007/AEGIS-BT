import os, sys, tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["JWT_SECRET"] = "test-secret"
os.environ["MQTT_TOPIC_PREFIX"] = "voltguard-test"        # separate namespace: never touches real data
os.environ["MQTT_HOST"] = ""                              # no real broker in tests
os.environ["LEGACY_DEVICE_ID"] = "legacy-esp32"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    from app import security
    from app.db import Base, engine, SessionLocal
    from app.main import app
    from app.chemistry import seed_profiles
    security._hits.clear()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        seed_profiles(db)
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def db():
    from app.db import SessionLocal
    with SessionLocal() as s:
        yield s


def register(client, email="a@x.com", name="A", pw="password123", **kw):
    r = client.post("/api/auth/register", json={"email": email, "name": name, "password": pw, **kw})
    assert r.status_code == 201, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}
