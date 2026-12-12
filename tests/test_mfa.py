import pytest
from django_otp.oath import totp
from django_otp.plugins.otp_static.models import StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice

pytestmark = pytest.mark.django_db(transaction=True)


def test_mfa_enrollment_and_single_use_recovery_tokens(api):
    enrollment = api.call("post", "/api/v1/auth/mfa/enroll").json()
    assert enrollment["provisioning_uri"].startswith("otpauth://")
    device = TOTPDevice.objects.get(pk=enrollment["device_id"])
    token = str(
        totp(
            device.bin_key, step=device.step, t0=device.t0, digits=device.digits, drift=device.drift
        )
    ).zfill(device.digits)
    api.call("post", "/api/v1/auth/mfa/confirm", {"token": token})
    recovery = api.call("post", "/api/v1/auth/mfa/recovery-tokens").json()["recovery_tokens"]
    assert len(recovery) == 10
    assert StaticToken.objects.count() == 10
    api.call("post", "/api/v1/auth/logout")
    api.token = api.client.get("/api/v1/auth/csrf").json()["csrf_token"]
    data = {"username": "owner", "password": "Test-owner-password!123"}
    api.call("post", "/api/v1/auth/login", data, expected=401)
    result = api.call("post", "/api/v1/auth/login", {**data, "token": recovery[0]}).json()
    api.token = result["csrf_token"]
    assert result["mfa_verified"]
    assert StaticToken.objects.count() == 9
    api.call("post", "/api/v1/auth/logout")
    api.token = api.client.get("/api/v1/auth/csrf").json()["csrf_token"]
    api.call("post", "/api/v1/auth/login", {**data, "token": recovery[0]}, expected=401)
