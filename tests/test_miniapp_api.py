"""Phase 2 Mini App API: initData validation, dev mode, CORS, rate limits, all endpoints."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from deutsch_lehrer.miniapp.api import create_app
from deutsch_lehrer.miniapp.security import (
    InitDataError,
    RateLimiter,
    client_key,
    is_direct_loopback,
    sign_init_data,
    verify_init_data,
)
from deutsch_lehrer.runtime import build_runtime
from deutsch_lehrer.settings import AppSettings, SettingsError, load_settings
from deutsch_lehrer.storage.repo import TOPICS
from tests.conftest import FAKE_TOKEN, FakeOpenAI, add_word
from tests.test_lessons import right_answer

USER = 4242
ORIGIN = "https://learner.github.io"


def init_data(user_id: int = USER, auth_date: int | None = None, token: str = FAKE_TOKEN,
              **extra: str) -> str:
    fields = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps({"id": user_id, "first_name": "Ahmed", "language_code": "de"},
                           separators=(",", ":")),
        **extra,
    }
    return sign_init_data(fields, token)


def tma(data: str | None = None) -> dict[str, str]:
    return {"Authorization": f"tma {data or init_data()}"}


# ---- initData validation -------------------------------------------------------------------

def test_valid_init_data():
    user = verify_init_data(init_data(), bot_token=FAKE_TOKEN, allowed_user_id=USER,
                            max_age=3600)
    assert user.id == USER and user.first_name == "Ahmed"


def test_signature_field_is_part_of_the_check():
    data = init_data(signature="abc")
    assert verify_init_data(data, bot_token=FAKE_TOKEN, allowed_user_id=USER, max_age=60).id


@pytest.mark.parametrize("mutate", [
    lambda d: d.replace("Ahmed", "Ahmad"),                     # tampered field
    lambda d: d.replace("hash=", "hash=0") [:-1],               # tampered hash
    lambda d: d + "&extra=1",                                   # added field
    lambda d: "&".join(p for p in d.split("&") if not p.startswith("hash=")),  # no hash
])
def test_tampered_init_data_is_rejected(mutate):
    with pytest.raises(InitDataError):
        verify_init_data(mutate(init_data()), bot_token=FAKE_TOKEN, allowed_user_id=USER,
                         max_age=3600)


def test_other_bot_token_is_rejected():
    data = init_data(token="987654321:" + "B" * 35)
    with pytest.raises(InitDataError, match="signature"):
        verify_init_data(data, bot_token=FAKE_TOKEN, allowed_user_id=USER, max_age=3600)


def test_expired_and_future_init_data():
    old = init_data(auth_date=int(time.time()) - 7200)
    with pytest.raises(InitDataError, match="expired"):
        verify_init_data(old, bot_token=FAKE_TOKEN, allowed_user_id=USER, max_age=3600)
    future = init_data(auth_date=int(time.time()) + 3600)
    with pytest.raises(InitDataError, match="future"):
        verify_init_data(future, bot_token=FAKE_TOKEN, allowed_user_id=USER, max_age=3600)


def test_wrong_user_is_rejected():
    with pytest.raises(InitDataError, match="not authorized"):
        verify_init_data(init_data(user_id=999), bot_token=FAKE_TOKEN, allowed_user_id=USER,
                         max_age=3600)


def test_loopback_detection():
    assert is_direct_loopback("127.0.0.1", "localhost:8000", {})
    assert is_direct_loopback("::1", "[::1]:8000", {})
    # Caddy also connects from 127.0.0.1, but adds forwarding headers / public host
    assert not is_direct_loopback("127.0.0.1", "localhost:8000", {"x-forwarded-for": "1.2.3.4"})
    assert not is_direct_loopback("127.0.0.1", "learn.duckdns.org", {})
    assert not is_direct_loopback("203.0.113.9", "localhost", {})


def test_client_key_trusts_forwarded_only_from_proxy():
    assert client_key("127.0.0.1", {"x-forwarded-for": "198.51.100.7, 10.0.0.1"}) == "198.51.100.7"
    assert client_key("203.0.113.9", {"x-forwarded-for": "198.51.100.7"}) == "203.0.113.9"


def test_rate_limiter_window():
    now = [0.0]
    limiter = RateLimiter(2, clock=lambda: now[0])
    assert limiter.check("a") is None and limiter.check("a") is None
    assert limiter.check("a") is not None and limiter.check("b") is None
    now[0] = 61
    assert limiter.check("a") is None


# ---- dev mode guard ----------------------------------------------------------------------

def test_dev_mode_refuses_public_address(app_settings):
    public = app_settings.model_copy(update={"miniapp_dev_mode": True, "api_host": "0.0.0.0"})
    with pytest.raises(SettingsError, match="non-loopback"):
        public.check_api()
    lan = app_settings.model_copy(update={"miniapp_dev_mode": True, "api_host": "192.168.1.5"})
    with pytest.raises(SettingsError):
        lan.check_api()
    with pytest.raises(SettingsError, match="public MINIAPP_ORIGIN"):
        app_settings.model_copy(update={"miniapp_dev_mode": True,
                                        "miniapp_origin": ORIGIN}).check_api()
    app_settings.model_copy(update={"miniapp_dev_mode": True}).check_api()  # loopback: fine


def test_api_main_exits_on_dev_mode_with_public_host(tmp_path, capsys, monkeypatch):
    from deutsch_lehrer.miniapp import main as api_main

    env = tmp_path / ".env"
    env.write_text(f"TELEGRAM_BOT_TOKEN={FAKE_TOKEN}\nTELEGRAM_ALLOWED_USER_ID={USER}\n"
                   "MINIAPP_DEV_MODE=true\nAPI_HOST=0.0.0.0\n", encoding="utf-8")
    for key in ("MINIAPP_DEV_MODE", "API_HOST"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(SystemExit) as exc:
        api_main.main(["--env-file", str(env)])
    assert exc.value.code == 2 and "non-loopback" in capsys.readouterr().err


def test_origin_and_url_validation():
    with pytest.raises(SettingsError):
        load_settings(None, {"MINIAPP_ORIGIN": "https://learner.github.io/Deutsch-Lehrer"})
    with pytest.raises(SettingsError):
        load_settings(None, {"MINIAPP_ORIGIN": "http://evil.example"})
    with pytest.raises(SettingsError):
        load_settings(None, {"TELEGRAM_MINI_APP_URL": "http://learner.github.io/app/"})
    s = load_settings(None, {"MINIAPP_ORIGIN": "https://learner.github.io/"})
    assert s.miniapp_origin == ORIGIN


# ---- endpoints ---------------------------------------------------------------------------

@pytest.fixture
def api(app_settings: AppSettings):
    settings = app_settings.model_copy(update={"miniapp_origin": ORIGIN,
                                               "llm_api_key": SecretStr("")})
    rt = build_runtime(settings, llm_client=FakeOpenAI([]))
    app = create_app(rt, settings)
    with TestClient(app, client=("127.0.0.1", 50000), base_url="http://localhost") as client:
        client.rt = rt  # type: ignore[attr-defined]
        yield client
    rt.db.close()


@pytest.fixture
def dev_api(app_settings: AppSettings):
    settings = app_settings.model_copy(update={"miniapp_dev_mode": True,
                                               "llm_api_key": SecretStr("")})
    rt = build_runtime(settings, llm_client=FakeOpenAI([]))
    with TestClient(create_app(rt, settings), client=("127.0.0.1", 50000),
                    base_url="http://localhost") as client:
        yield client
    rt.db.close()


def seed(rt, n: int = 4) -> list[int]:
    return [add_word(rt.repo, w, category="noun", article="die", topic=TOPICS[5],
                     meaning=f"the {w.lower()}", example=f"Die {w} ist heute wirklich wichtig.",
                     translation="It matters.")
            for w in ("Entscheidung", "Anforderung", "Bewerbung", "Erfahrung")[:n]]


def test_health_needs_no_auth(api):
    assert api.get("/api/health").json() == {"status": "ok"}


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Bearer abc"},
    {"Authorization": "tma garbage"},
    {"Authorization": "dev"},  # dev mode is off here
])
def test_every_endpoint_requires_valid_init_data(api, headers):
    for method, path in (("GET", "/api/bootstrap"), ("GET", "/api/path"),
                         ("POST", "/api/lessons"), ("GET", "/api/review"),
                         ("GET", "/api/words"), ("PATCH", "/api/settings"),
                         ("GET", "/api/profile"), ("GET", "/api/audio/vocab/1")):
        assert api.request(method, path, headers=headers).status_code == 401, path


def test_wrong_user_and_expired_get_401(api):
    assert api.get("/api/bootstrap", headers=tma(init_data(user_id=1))).status_code == 401
    expired = init_data(auth_date=int(time.time()) - 3 * 86400)
    assert api.get("/api/bootstrap", headers=tma(expired)).status_code == 401


def test_user_id_from_frontend_is_ignored(api):
    response = api.get("/api/bootstrap?user_id=1", headers={**tma(), "X-User-Id": "1"})
    assert response.status_code == 200 and response.json()["user"]["first_name"] == "Ahmed"


def test_cors_allows_only_the_mini_app_origin(api):
    ok = api.options("/api/path", headers={"Origin": ORIGIN,
                                           "Access-Control-Request-Method": "GET",
                                           "Access-Control-Request-Headers": "authorization"})
    assert ok.headers.get("access-control-allow-origin") == ORIGIN
    bad = api.options("/api/path", headers={"Origin": "https://evil.example",
                                            "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in bad.headers
    got = api.get("/api/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in got.headers


def test_rate_limit_returns_429(app_settings):
    settings = app_settings.model_copy(update={"api_rate_limit_per_minute": 10,
                                               "llm_api_key": SecretStr("")})
    rt = build_runtime(settings, llm_client=FakeOpenAI([]))
    with TestClient(create_app(rt, settings), client=("127.0.0.1", 1)) as client:
        codes = [client.get("/api/path", headers=tma()).status_code for _ in range(12)]
    assert codes[:10] == [200] * 10 and codes[10] == 429
    rt.db.close()


def test_dev_mode_accepts_local_requests_only(dev_api):
    assert dev_api.get("/api/bootstrap", headers={"Authorization": "dev"}).json()["user"]["dev"]
    proxied = dev_api.get("/api/bootstrap", headers={"Authorization": "dev",
                                                     "X-Forwarded-For": "203.0.113.5"})
    assert proxied.status_code == 401
    public_host = dev_api.get("/api/bootstrap", headers={"Authorization": "dev",
                                                         "Host": "learn.duckdns.org"})
    assert public_host.status_code == 401


def test_dev_mode_rejects_remote_peer(app_settings):
    settings = app_settings.model_copy(update={"miniapp_dev_mode": True,
                                               "llm_api_key": SecretStr("")})
    rt = build_runtime(settings, llm_client=FakeOpenAI([]))
    with TestClient(create_app(rt, settings), client=("198.51.100.4", 1),
                    base_url="http://localhost") as client:
        assert client.get("/api/path", headers={"Authorization": "dev"}).status_code == 401
    rt.db.close()


def test_bootstrap_path_and_full_lesson_over_http(api):
    ids = seed(api.rt)
    boot = api.get("/api/bootstrap", headers=tma()).json()
    assert boot["settings"]["hearts_enabled"] is False and boot["ai_available"] is False
    assert boot["xp"] == {"today": 0, "goal": 30}
    units = api.get("/api/path", headers=tma()).json()["units"]
    assert next(u for u in units if u["key"] == "education")["lessons"][0]["state"] == "current"

    state = api.post("/api/lessons", json={"unit": "education", "lesson": 0},
                     headers=tma()).json()
    assert state["item"]["kind"] == "intro" and state["item"]["vocab"]["id"] == ids[0]
    seen_types = set()
    while state["item"] is not None:
        item = state["item"]
        seen_types.add(item["type"])
        response = api.post(f"/api/lessons/{state['run_id']}/answer",
                            json={"item_id": item["id"], "answer": right_answer(item)},
                            headers=tma())
        assert response.status_code == 200, response.text
        state = response.json()
    assert state["summary"]["status"] == "completed"
    assert {"intro", "mc_meaning", "pairs"} <= seen_types
    profile = api.get("/api/profile", headers=tma()).json()
    assert profile["xp"]["today"] == state["summary"]["xp"] > 0
    assert profile["streak"]["current"] == 1
    # the bot sees the same progress
    assert all(api.rt.repo.progress(v).stage >= 2 for v in ids)


def test_lesson_errors(api):
    seed(api.rt)
    assert api.post("/api/lessons", json={"unit": "nope", "lesson": 0},
                    headers=tma()).status_code == 400
    state = api.post("/api/lessons", json={"unit": "education", "lesson": 0},
                     headers=tma()).json()
    wrong_item = api.post(f"/api/lessons/{state['run_id']}/answer",
                          json={"item_id": "not-current", "answer": {}}, headers=tma())
    assert wrong_item.status_code == 409
    assert api.get("/api/lessons/unknown", headers=tma()).status_code == 404
    assert api.get(f"/api/lessons/{state['run_id']}", headers=tma()).json()["item"]


def test_review_rate_and_undo(api):
    vid = seed(api.rt, 1)[0]
    api.rt.repo.mark_delivered(vid)
    queue = api.get("/api/review", headers=tma()).json()
    assert queue["cards"][0]["id"] == vid
    rated = api.post("/api/review/rate", json={"vocab_id": vid, "rating": "easy"},
                     headers=tma()).json()
    assert rated["undo_token"] and rated["xp"] == 2 and rated["due"]
    assert api.post("/api/review/undo", json={"token": rated["undo_token"]},
                    headers=tma()).json() == {"vocab_id": vid}
    assert api.post("/api/review/undo", json={"token": rated["undo_token"]},
                    headers=tma()).status_code == 410
    assert api.post("/api/review/rate", json={"vocab_id": vid, "rating": "meh"},
                    headers=tma()).status_code == 400


def test_words_search_save_and_explain_offline(api):
    vid = seed(api.rt, 2)[0]
    api.rt.repo.mark_delivered(vid)
    words = api.get("/api/words?q=entsch", headers=tma()).json()["words"]
    assert [w["id"] for w in words] == [vid]
    assert api.post(f"/api/words/{vid}/save", headers=tma()).json() == {"saved": True}
    assert [w["id"] for w in api.get("/api/words?saved=true", headers=tma()).json()["words"]] == [vid]
    explained = api.get(f"/api/words/{vid}/explain", headers=tma()).json()
    assert explained["source"] == "offline" and "<" not in explained["text"]
    assert api.post("/api/words/999/save", headers=tma()).status_code == 404


def test_settings_patch_is_validated_and_shared(api):
    patched = api.patch("/api/settings", json={"daily_xp_goal": 60, "animations": False},
                        headers=tma())
    assert patched.status_code == 200 and patched.json()["daily_xp_goal"] == 60
    assert api.rt.repo.settings().animations is False  # the bot reads the same table
    assert api.patch("/api/settings", json={"daily_xp_goal": 1},
                     headers=tma()).status_code == 400
    assert api.patch("/api/settings", json={"timezone": "UTC"},
                     headers=tma()).status_code == 400  # not editable here
    bad_times = api.patch("/api/settings", json={"start_time": "18:00", "end_time": "09:00"},
                          headers=tma())
    assert bad_times.status_code == 400 and api.rt.repo.settings().start_time == "08:00"


def test_audio_endpoint(api, monkeypatch):
    vid = seed(api.rt, 1)[0]
    target = api.rt.settings.audio_cache_dir / "x.mp3"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"ID3fake")
    calls: list[str] = []

    async def fake_audio(text: str) -> Any:
        calls.append(text)
        return target

    monkeypatch.setattr(api.rt.pronouncer, "audio", fake_audio)
    response = api.get(f"/api/audio/vocab/{vid}", headers=tma())
    assert response.status_code == 200 and response.headers["content-type"] == "audio/mpeg"
    assert calls == ["die Entscheidung"]
    assert api.get("/api/audio/connector/0", headers=tma()).status_code == 200
    assert api.get("/api/audio/connector/99", headers=tma()).status_code == 404


def test_no_secrets_in_responses(api):
    body = api.get("/api/bootstrap", headers=tma()).text + api.get(
        "/api/settings", headers=tma()).text
    assert FAKE_TOKEN not in body and "sk-or" not in body
