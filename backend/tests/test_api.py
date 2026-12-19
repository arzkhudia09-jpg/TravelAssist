import base64
import json
import logging
import smtplib
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import email as email_module
from app import main as main_module
from app.config import settings
from app.email import send_invitation_email
from app.main import create_app
from app.providers import rank_routes


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main_module, "send_invitation_email", lambda *_args: None)
    app = create_app(f"sqlite:///{tmp_path / 'test.db'}")
    with TestClient(app) as test_client:
        yield test_client


def register(client, email="a@example.com", username="traveler"):
    response = client.post("/api/auth/register", json={
        "email": email, "username": username, "password": "secure-password-123",
    })
    assert response.status_code == 201, response.text
    data = response.json()
    return data["user"], {"Authorization": f"Bearer {data['access_token']}"}


def test_readiness_requires_database_schema(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'uninitialized.db'}", auto_create_tables=False)
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["detail"] == "Database schema is not initialized"


def test_guest_can_use_app_and_upgrade_without_losing_trips(client):
    guest_response = client.post("/api/auth/guest")
    assert guest_response.status_code == 201
    guest_data = guest_response.json()
    guest_headers = {"Authorization": f"Bearer {guest_data['access_token']}"}

    trip = client.post(
        "/api/trips", headers=guest_headers, json={"name": "Guest trip", "destination": "Jaipur"},
    ).json()
    upgrade = client.post(
        "/api/auth/upgrade",
        headers=guest_headers,
        json={"email": "traveler@example.com", "username": "traveler", "password": "secure-password-123"},
    )
    assert upgrade.status_code == 200
    upgraded_headers = {"Authorization": f"Bearer {upgrade.json()['access_token']}"}
    assert upgrade.json()["user"]["email"] == "traveler@example.com"
    assert client.get("/api/trips", headers=upgraded_headers).json()[0]["id"] == trip["id"]

    second_guest = client.post("/api/auth/guest")
    assert second_guest.status_code == 201
    assert second_guest.json()["user"]["email"].endswith("@guest.travelassist.invalid")


def test_auth_trip_invitation_and_expense_settlement(client):
    owner, owner_headers = register(client)
    guest, guest_headers = register(client, "b@example.com", "guest")

    trip = client.post("/api/trips", headers=owner_headers, json={"name": "Weekend", "destination": "Pune"}).json()
    invitation = client.post(
        f"/api/trips/{trip['id']}/invitations", headers=owner_headers, json={"email": guest["email"]},
    ).json()
    accepted = client.post(f"/api/invitations/{invitation['id']}/accept", headers=guest_headers)
    assert accepted.status_code == 200

    expense = client.post(f"/api/trips/{trip['id']}/expenses", headers=owner_headers, json={
        "amount": 100, "description": "Cab", "participants": [owner["id"], guest["id"]],
    })
    assert expense.status_code == 201, expense.text
    assert sum(expense.json()["shares"].values()) == 100

    settlement = client.get(f"/api/trips/{trip['id']}/settlements", headers=guest_headers)
    assert settlement.status_code == 200
    assert settlement.json()["suggested_transfers"] == [{
        "from_user_id": guest["id"], "to_user_id": owner["id"], "amount": 50,
    }]
    assert client.get("/api/dashboard", headers=guest_headers).json()["upcoming"][0]["id"] == trip["id"]


def test_invitation_sends_email_to_entered_address(client, monkeypatch):
    sent = []
    monkeypatch.setattr(main_module, "send_invitation_email", lambda *args: sent.append(args))
    _, owner_headers = register(client)
    trip = client.post(
        "/api/trips", headers=owner_headers, json={"name": "Coastal weekend", "destination": "Goa"},
    ).json()

    response = client.post(
        f"/api/trips/{trip['id']}/invitations",
        headers=owner_headers,
        json={"email": "friend@example.com"},
    )

    assert response.status_code == 201
    assert sent == [("friend@example.com", "Coastal weekend", "traveler", "a@example.com")]


def test_invitation_is_not_saved_when_email_delivery_fails(client, monkeypatch):
    def fail_to_send(*_args):
        raise OSError("SMTP connection failed")

    monkeypatch.setattr(main_module, "send_invitation_email", fail_to_send)
    _, owner_headers = register(client)
    _, invitee_headers = register(client, "friend@example.com", "friend")
    trip = client.post(
        "/api/trips", headers=owner_headers, json={"name": "Coastal weekend", "destination": "Goa"},
    ).json()

    response = client.post(
        f"/api/trips/{trip['id']}/invitations",
        headers=owner_headers,
        json={"email": "friend@example.com"},
    )

    assert response.status_code == 502
    assert client.get("/api/invitations", headers=invitee_headers).json() == []


def test_invitation_email_configuration_failure_is_logged(client, monkeypatch, caplog):
    def fail_without_configuration(*_args):
        raise main_module.EmailConfigurationError("Mailjet sender is not configured")

    monkeypatch.setattr(main_module, "send_invitation_email", fail_without_configuration)
    _, owner_headers = register(client)
    trip = client.post(
        "/api/trips", headers=owner_headers, json={"name": "Coastal weekend", "destination": "Goa"},
    ).json()

    with caplog.at_level(logging.INFO):
        response = client.post(
            f"/api/trips/{trip['id']}/invitations",
            headers=owner_headers,
            json={"email": "friend@example.com"},
        )

    assert response.status_code == 503
    assert "Attempting trip invitation email via" in caplog.text
    assert "Trip invitation email configuration error: Mailjet sender is not configured" in caplog.text


def test_invitation_email_uses_configured_smtp_credentials(monkeypatch):
    class FakeSMTP:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ("smtp.example.com", 587, 15)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def starttls(self, context):
            assert context is not None

        def login(self, email, password):
            assert (email, password) == ("sender@example.com", "smtp-app-password")

        def send_message(self, message):
            assert message["To"] == "friend@example.com"
            assert message["Subject"] == "Trip invitation: Mountain trip"
            assert "traveler has invited you to Mountain trip." in message.get_content()
            assert "Sender email: sender@example.com" in message.get_content()
            assert (
                "https://github.com/arzkhudia09-jpg/TravelAssist/releases/latest/download/TravelAssist.apk"
                in message.get_content()
            )
            return {}

    monkeypatch.setattr(settings, "smtp_email", "sender@example.com")
    monkeypatch.setattr(settings, "smtp_password", "smtp-app-password")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "mailjet_api_key", "")
    monkeypatch.setattr(settings, "mailjet_secret_key", "")
    monkeypatch.setattr(settings, "mailjet_from_email", "")
    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)

    send_invitation_email(
        "friend@example.com", "Mountain trip", "traveler", "sender@example.com",
    )


def test_invitation_email_uses_resend_api_when_configured(monkeypatch):
    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    requests = []

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        return FakeResponse()

    monkeypatch.setattr(settings, "resend_api_key", "resend-test-key")
    monkeypatch.setattr(settings, "email_from", "Travel Assist <invites@example.com>")
    monkeypatch.setattr(settings, "smtp_email", "")
    monkeypatch.setattr(settings, "smtp_password", "")
    monkeypatch.setattr(settings, "mailjet_api_key", "")
    monkeypatch.setattr(settings, "mailjet_secret_key", "")
    monkeypatch.setattr(settings, "mailjet_from_email", "")
    monkeypatch.setattr(email_module, "urlopen", fake_urlopen)

    send_invitation_email(
        "friend@example.com", "Mountain trip", "traveler", "sender@example.com",
    )

    request, timeout = requests[0]
    payload = json.loads(request.data)
    assert request.full_url == "https://api.resend.com/emails"
    assert request.headers["Authorization"] == "Bearer resend-test-key"
    assert timeout == 15
    assert payload["from"] == "Travel Assist <invites@example.com>"
    assert payload["to"] == ["friend@example.com"]
    assert payload["subject"] == "Trip invitation: Mountain trip"
    assert "traveler has invited you to Mountain trip." in payload["text"]
    assert "Sender email: sender@example.com" in payload["text"]
    assert "TravelAssist/releases/latest/download/TravelAssist.apk" in payload["text"]


def test_invitation_email_uses_mailjet_api_when_configured(monkeypatch):
    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self):
            return b'{"Messages":[{"Status":"success"}]}'

    requests = []

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        return FakeResponse()

    monkeypatch.setattr(settings, "mailjet_api_key", "mailjet-api-key")
    monkeypatch.setattr(settings, "mailjet_secret_key", "mailjet-secret-key")
    monkeypatch.setattr(settings, "mailjet_from_email", "sender@gmail.com")
    monkeypatch.setattr(settings, "mailjet_from_name", "Travel Assist")
    monkeypatch.setattr(settings, "resend_api_key", "resend-existing-key")
    monkeypatch.setattr(settings, "smtp_email", "")
    monkeypatch.setattr(settings, "smtp_password", "")
    monkeypatch.setattr(email_module, "urlopen", fake_urlopen)

    send_invitation_email(
        "friend@example.com", "Mountain trip", "traveler", "sender@example.com",
    )

    request, timeout = requests[0]
    payload = json.loads(request.data)
    assert request.full_url == "https://api.mailjet.com/v3.1/send"
    encoded_credentials = request.headers["Authorization"].removeprefix("Basic ")
    assert base64.b64decode(encoded_credentials).decode() == "mailjet-api-key:mailjet-secret-key"
    assert timeout == 15
    assert payload["Messages"][0]["From"] == {
        "Email": "sender@gmail.com",
        "Name": "Travel Assist",
    }
    assert payload["Messages"][0]["To"] == [{"Email": "friend@example.com"}]
    assert payload["Messages"][0]["Subject"] == "Trip invitation: Mountain trip"
    assert "traveler has invited you to Mountain trip." in payload["Messages"][0]["TextPart"]


def test_mailjet_http_200_with_message_error_fails_delivery(monkeypatch):
    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self):
            return b'{"Messages":[{"Status":"error","Errors":[{"ErrorMessage":"Sender not verified"}]}]}'

    monkeypatch.setattr(settings, "mailjet_api_key", "mailjet-api-key")
    monkeypatch.setattr(settings, "mailjet_secret_key", "mailjet-secret-key")
    monkeypatch.setattr(settings, "mailjet_from_email", "sender@gmail.com")
    monkeypatch.setattr(email_module, "urlopen", lambda *_args, **_kwargs: FakeResponse())

    with pytest.raises(email_module.EmailDeliveryError, match="did not accept"):
        send_invitation_email(
            "friend@example.com", "Mountain trip", "traveler", "sender@example.com",
        )


def test_private_trip_and_expense_input_validation(client):
    _, owner_headers = register(client)
    _, stranger_headers = register(client, "stranger@example.com", "stranger")
    trip = client.post("/api/trips", headers=owner_headers, json={"name": "Private", "destination": "Delhi"}).json()
    response = client.get(f"/api/trips/{trip['id']}", headers=stranger_headers)
    assert response.status_code == 404

    invalid = client.post(f"/api/trips/{trip['id']}/expenses", headers=owner_headers, json={
        "amount": 100, "description": "Invalid shares", "participants": [trip["id"]],
        "shares": {trip["id"]: 40},
    })
    assert invalid.status_code == 422


def test_unconfigured_provider_fails_closed_and_demo_is_labelled(client, monkeypatch):
    _, headers = register(client)
    request = {"source": "Delhi", "destination": "Jaipur"}
    unavailable = client.post("/api/routes/search", headers=headers, json=request)
    assert unavailable.status_code == 503
    assert unavailable.json()["detail"]["code"] == "provider_unavailable"
    stays = client.post("/api/stays/search", headers=headers, json={"destination": "Jaipur"})
    assert stays.status_code == 503

    monkeypatch.setattr(settings, "demo_mode", True)
    demo = client.post("/api/routes/search", headers=headers, json=request)
    assert demo.status_code == 200
    assert demo.json()["data_status"] == "demo"
    assert demo.json()["routes"][0]["is_bookable"] is False
    assert demo.json()["routes"][0]["fare_inr"] == 999


def test_route_recommendations_respect_budget_and_real_provider_values():
    result = {"routes": [
        {"id": "cheap", "fare_inr": 100, "duration_minutes": 500},
        {"id": "fast", "fare_inr": 800, "duration_minutes": 100},
        {"id": "balanced", "fare_inr": 300, "duration_minutes": 250},
        {"id": "slow", "fare_inr": 400, "duration_minutes": 400},
    ]}
    ranked = rank_routes(result, budget=500, preference="fastest")
    assert ranked["recommendations"] == {"cheapest": "cheap", "fastest": "balanced", "balanced": "balanced"}
    assert ranked["preferred_option"] == "balanced"
    assert ranked["routes"][1]["budget_status"] == "over_budget"


def test_location_sharing_expires_and_can_be_stopped(client):
    _, owner_headers = register(client)
    _, guest_headers = register(client, "guest@example.com", "guest")
    trip = client.post("/api/trips", headers=owner_headers, json={"name": "Hike", "destination": "Manali"}).json()
    invite = client.post(f"/api/trips/{trip['id']}/invitations", headers=owner_headers,
                         json={"email": "guest@example.com"}).json()
    client.post(f"/api/invitations/{invite['id']}/accept", headers=guest_headers)

    session_id = str(uuid4())
    started = client.post(f"/api/trips/{trip['id']}/location/me/start", headers=guest_headers, json={
        "session_id": session_id, "duration_minutes": 5,
    })
    assert started.status_code == 200
    update = client.put(f"/api/trips/{trip['id']}/location/me", headers=guest_headers, json={
        "session_id": session_id, "latitude": 32.24, "longitude": 77.19, "duration_minutes": 5,
    })
    assert update.status_code == 200
    visible = client.get(f"/api/trips/{trip['id']}/locations", headers=owner_headers).json()
    assert len(visible) == 1 and visible[0]["user_id"]
    stopped = client.delete(f"/api/trips/{trip['id']}/location/me", headers=guest_headers,
                            params={"session_id": session_id})
    assert stopped.status_code == 204
    assert client.get(f"/api/trips/{trip['id']}/locations", headers=owner_headers).json() == []
    stale_update = client.put(f"/api/trips/{trip['id']}/location/me", headers=guest_headers, json={
        "session_id": session_id, "latitude": 32.24, "longitude": 77.19, "duration_minutes": 5,
    })
    assert stale_update.status_code == 409
    restarted = client.post(f"/api/trips/{trip['id']}/location/me/start", headers=guest_headers, json={
        "session_id": str(uuid4()), "duration_minutes": 5,
    })
    assert restarted.status_code == 200


def test_websocket_chat_authenticates_and_persists(client):
    _, headers = register(client)
    trip = client.post("/api/trips", headers=headers, json={"name": "Chat", "destination": "Goa"}).json()
    with client.websocket_connect(
        f"/api/trips/{trip['id']}/chat", headers=headers,
    ) as websocket:
        websocket.send_text("Meet at the station")
        message = websocket.receive_json()
        assert message["message"] == "Meet at the station"
    with client.websocket_connect(f"/api/trips/{trip['id']}/chat", headers=headers) as reconnect:
        assert reconnect.receive_json()["message"] == "Meet at the station"


def test_chat_broadcast_reaches_other_trip_members(client):
    owner, owner_headers = register(client)
    _, guest_headers = register(client, "guest@example.com", "guest")
    trip = client.post("/api/trips", headers=owner_headers, json={"name": "Group chat", "destination": "Agra"}).json()
    invite = client.post(f"/api/trips/{trip['id']}/invitations", headers=owner_headers,
                         json={"email": "guest@example.com"}).json()
    client.post(f"/api/invitations/{invite['id']}/accept", headers=guest_headers)
    with client.websocket_connect(f"/api/trips/{trip['id']}/chat", headers=owner_headers) as owner_socket:
        with client.websocket_connect(f"/api/trips/{trip['id']}/chat", headers=guest_headers) as guest_socket:
            owner_socket.send_text("At the entrance")
            assert owner_socket.receive_json()["sender_id"] == owner["id"]
            assert guest_socket.receive_json()["message"] == "At the entrance"


def test_itinerary_and_assistant_context_use_stored_data(client):
    _, headers = register(client)
    trip = client.post("/api/trips", headers=headers, json={"name": "Actual plans", "destination": "Kochi"}).json()
    added = client.post(f"/api/trips/{trip['id']}/itinerary", headers=headers, json={
        "title": "Museum", "details": "Visit at 10",
    })
    assert added.status_code == 201
    context = client.get(f"/api/trips/{trip['id']}/assistant/context", headers=headers)
    assert context.status_code == 200
    assert context.json()["itinerary"][0]["title"] == "Museum"
    assert context.json()["data_status"] == "actual_application_data"
    assert context.json()["ai_provider"] == "not_configured"


def test_saved_routes_are_private_and_deletable(client):
    _, owner_headers = register(client)
    _, other_headers = register(client, "other@example.com", "other")
    saved = client.post("/api/saved-routes", headers=owner_headers, json={
        "source": "Mumbai", "destination": "Pune", "result": {"data_status": "demo"},
    })
    assert saved.status_code == 201
    route_id = saved.json()["id"]
    assert client.get("/api/saved-routes", headers=owner_headers).json()[0]["id"] == route_id
    assert client.get("/api/saved-routes", headers=other_headers).json() == []
    assert client.delete(f"/api/saved-routes/{route_id}", headers=other_headers).status_code == 404
    assert client.delete(f"/api/saved-routes/{route_id}", headers=owner_headers).status_code == 204


def test_integration_management_is_admin_only_and_never_returns_credentials(client, monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setattr(settings, "admin_emails", "a@example.com")
    monkeypatch.setattr(settings, "integration_encryption_key", Fernet.generate_key().decode())
    _, admin_headers = register(client)
    _, user_headers = register(client, "user@example.com", "regular")

    catalog = client.get("/api/integrations", headers=user_headers)
    assert catalog.status_code == 200
    assert catalog.json()["is_admin"] is False
    assert client.post("/api/admin/integrations", headers=user_headers, json={
        "provider_id": "google_maps",
        "display_name": "Maps",
        "credentials": {"api_key": "do-not-return-this"},
    }).status_code == 403

    configured = client.post("/api/admin/integrations", headers=admin_headers, json={
        "provider_id": "google_maps",
        "display_name": "Maps production",
        "credentials": {"api_key": "do-not-return-this"},
        "options": {"region": "IN"},
    })
    assert configured.status_code == 201, configured.text
    integration_id = configured.json()["id"]
    response_text = client.get("/api/integrations", headers=admin_headers).text
    assert "do-not-return-this" not in response_text
    assert configured.json()["status"] == "configuration_required"

    tested = client.post(f"/api/admin/integrations/{integration_id}/test", headers=admin_headers)
    assert tested.status_code == 200
    assert tested.json()["status"] == "provider_unavailable"
    assert client.patch(f"/api/admin/integrations/{integration_id}", headers=admin_headers,
                        json={"enabled": True}).status_code == 409
    assert client.delete(f"/api/admin/integrations/{integration_id}", headers=admin_headers).status_code == 204


def test_user_addons_are_private_and_persisted(client):
    _, owner_headers = register(client)
    _, other_headers = register(client, "other@example.com", "other")
    enabled = client.put("/api/addons/weather", headers=owner_headers, json={"enabled": True})
    assert enabled.status_code == 200
    assert enabled.json() == {"id": "weather", "enabled": True}
    assert next(item for item in client.get("/api/addons", headers=owner_headers).json()
                if item["id"] == "weather")["enabled"] is True
    assert next(item for item in client.get("/api/addons", headers=other_headers).json()
                if item["id"] == "weather")["enabled"] is False
    assert client.put("/api/addons/not-supported", headers=owner_headers,
                      json={"enabled": True}).status_code == 404
