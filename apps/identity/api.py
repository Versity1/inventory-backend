import hashlib
import hmac
import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.http import HttpResponse
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django_otp import login as otp_login
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice
from ninja import Router

from apps.common.errors import DomainError
from apps.common.schemas import Input, LoginInput, TokenInput
from apps.identity.models import LoginAttempt, User

router = Router(tags=["Authentication"])


def _throttle(request, identity):
    keys = [
        f"user:{identity.lower()}",
        f"ip:{request.META.get('REMOTE_ADDR', '')}",
    ]
    hashes = [
        hmac.new(settings.SECRET_KEY.encode(), key.encode(), hashlib.sha256).hexdigest()
        for key in keys
    ]
    cutoff = timezone.now() - timedelta(minutes=10)
    for index, fingerprint in enumerate(hashes):
        limit = 10 if index == 0 else 100
        if (
            LoginAttempt.objects.filter(
                fingerprint=fingerprint, succeeded=False, created_at__gte=cutoff
            ).count()
            >= limit
        ):
            raise DomainError("rate_limited", "Too many attempts; try again later.", 429)
    return hashes


def _attempt(hashes, succeeded=False):
    LoginAttempt.objects.bulk_create(
        [LoginAttempt(fingerprint=value, succeeded=succeeded) for value in hashes]
    )


def _verify(user, token):
    for device in TOTPDevice.objects.filter(user=user, confirmed=True).order_by("id"):
        with transaction.atomic():
            locked = TOTPDevice.objects.select_for_update().get(pk=device.pk)
            if locked.verify_token(token):
                return locked
    for device in StaticDevice.objects.filter(user=user, confirmed=True).order_by("id"):
        with transaction.atomic():
            locked = StaticDevice.objects.select_for_update().get(pk=device.pk)
            if locked.verify_token(token):
                return locked
    return None


@router.get("/csrf", auth=None, response=dict)
def csrf(request, response: HttpResponse):
    response["Cache-Control"] = "no-store"
    return {"csrf_token": get_token(request)}


@router.post("/login", auth=None, response={200: dict, 201: dict, 202: dict})
def sign_in(request, data: LoginInput):
    hashes = _throttle(request, data.username)
    user = authenticate(request, username=data.username, password=data.password)
    if user is None:
        _attempt(hashes)
        raise DomainError("invalid_credentials", "Invalid sign-in credentials.", 401)
    has_mfa = TOTPDevice.objects.filter(user=user, confirmed=True).exists()
    device = _verify(user, data.token) if has_mfa and data.token else None
    if has_mfa and device is None:
        _attempt(hashes)
        raise DomainError("mfa_required", "Supply a valid MFA or recovery token.", 401)
    login(request, user)
    if device:
        otp_login(request, device)
    _attempt(hashes, succeeded=True)
    return {
        "id": str(user.id),
        "username": user.username,
        "csrf_token": get_token(request),
        "mfa_verified": device is not None,
    }


@router.post("/logout", response={200: dict, 201: dict, 202: dict})
def sign_out(request):
    logout(request)
    return {"signed_out": True}


@router.get("/me", response=dict)
def me(request):
    return {
        "id": str(request.user.id),
        "username": request.user.username,
        "mfa_enrolled": TOTPDevice.objects.filter(user=request.user, confirmed=True).exists(),
        "mfa_verified": request.user.is_verified(),
    }


@router.post("/mfa/enroll", response={200: dict, 201: dict, 202: dict})
def enroll(request):
    if TOTPDevice.objects.filter(user=request.user, confirmed=True).exists():
        raise DomainError(
            "mfa_already_enrolled",
            "Use your current MFA device; recovery/removal requires verified access.",
        )
    with transaction.atomic():
        User.objects.select_for_update().get(pk=request.user.pk)
        TOTPDevice.objects.filter(user=request.user, confirmed=False).delete()
        device = TOTPDevice.objects.create(user=request.user, name="Versity Stock", confirmed=False)
    return {"device_id": device.id, "provisioning_uri": device.config_url}


@router.post("/mfa/confirm", response={200: dict, 201: dict, 202: dict})
def confirm(request, data: TokenInput):
    hashes = _throttle(request, request.user.username)
    with transaction.atomic():
        device = (
            TOTPDevice.objects.select_for_update()
            .filter(user=request.user, confirmed=False)
            .first()
        )
        if device is None or not device.verify_token(data.token):
            valid = False
        else:
            device.confirmed = True
            device.save(update_fields=["confirmed"])
            valid = True
    if not valid:
        _attempt(hashes)
        raise DomainError("invalid_token", "Invalid MFA token.", 401)
    otp_login(request, device)
    logging.getLogger("versity.security").info(
        "mfa_enrolled actor=%s request_id=%s", request.user.pk, request.request_id
    )
    return {"enrolled": True}


@router.post("/mfa/challenge", response={200: dict, 201: dict, 202: dict})
def challenge(request, data: TokenInput):
    hashes = _throttle(request, request.user.username)
    device = _verify(request.user, data.token)
    if device is None:
        _attempt(hashes)
        raise DomainError("invalid_token", "Invalid MFA token.", 401)
    otp_login(request, device)
    return {"verified": True}


@router.post("/mfa/recovery-tokens", response={200: dict, 201: dict, 202: dict})
def recovery_tokens(request):
    if not request.user.is_verified():
        raise DomainError("mfa_required", "Verify MFA before generating recovery tokens.", 403)
    with transaction.atomic():
        User.objects.select_for_update().get(pk=request.user.pk)
        device, created = StaticDevice.objects.get_or_create(
            user=request.user, name="recovery", confirmed=True
        )
        device.token_set.all().delete()
        tokens = [StaticToken.random_token() for _ in range(10)]
        StaticToken.objects.bulk_create(
            [StaticToken(device=device, token=value) for value in tokens]
        )
    return {"recovery_tokens": tokens}


class DeviceRemovalInput(TokenInput):
    password: str


@router.post("/mfa/remove", response={200: dict, 201: dict, 202: dict})
def remove_device(request, data: DeviceRemovalInput):
    hashes = _throttle(request, request.user.username)
    if not request.user.check_password(data.password) or _verify(request.user, data.token) is None:
        _attempt(hashes)
        raise DomainError(
            "invalid_credentials", "Fresh password and MFA verification are required.", 401
        )
    actor_id = request.user.id
    with transaction.atomic():
        User.objects.select_for_update().get(pk=actor_id)
        TOTPDevice.objects.filter(user_id=actor_id).delete()
        StaticDevice.objects.filter(user_id=actor_id).delete()
    logout(request)
    logging.getLogger("versity.security").info(
        "mfa_removed actor=%s request_id=%s", actor_id, request.request_id
    )
    return {"removed": True, "signed_out": True}


class PasswordResetInput(Input):
    email: str


class PasswordConfirmInput(Input):
    uid: str
    token: str
    new_password: str


@router.post("/password-reset", auth=None, response={200: dict, 201: dict, 202: dict})
def password_reset(request, data: PasswordResetInput):
    hashes = _throttle(request, data.email)
    _attempt(hashes)
    for user in User.objects.filter(email__iexact=data.email, is_active=True):
        if user.has_usable_password():
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            send_mail(
                "Versity Stock password reset",
                f"Use these credentials in the password reset form.\nUser: {uid}\nToken: {token}",
                settings.DEFAULT_FROM_EMAIL,
                [user.email],
            )
    return {"accepted": True}


@router.post("/password-reset/confirm", auth=None, response={200: dict, 201: dict, 202: dict})
def password_confirm(request, data: PasswordConfirmInput):
    hashes = _throttle(request, data.uid)
    try:
        user = User.objects.get(pk=force_str(urlsafe_base64_decode(data.uid)), is_active=True)
    except (ValueError, TypeError, User.DoesNotExist, ValidationError, UnicodeError):
        user = None
    if user is None or not default_token_generator.check_token(user, data.token):
        _attempt(hashes)
        raise DomainError("invalid_reset", "The reset credentials are invalid or expired.", 401)
    try:
        validate_password(data.new_password, user)
    except ValidationError as exc:
        raise DomainError(
            "weak_password", "Choose a stronger password.", 422, {"password": exc.messages}
        ) from None
    user.set_password(data.new_password)
    user.save(update_fields=["password"])
    return {"password_changed": True}
