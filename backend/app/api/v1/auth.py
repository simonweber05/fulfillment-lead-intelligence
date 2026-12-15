import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.api.deps import get_auth_service, get_current_user, get_integration_service
from app.auth.auth_service import (
    AuthConflictError,
    AuthError,
    AuthRateLimitError,
    AuthService,
)
from app.auth.integration_service import IntegrationService
from app.auth.rate_limit import auth_rate_limiter
from app.auth.security import SESSION_COOKIE_NAME, SESSION_TTL_DAYS
from app.core.config import settings
from app.db.models.auth_models import User
from app.dtos.auth import (
    ChangeEmailRequest,
    ChangePasswordRequest,
    DeleteAccountRequest,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    PasswordActionResponse,
    ProfileUpdateRequest,
    RegisterRequest,
    ResetPasswordRequest,
    RevokeSessionsResponse,
    UserRead,
    UserSessionRead,
)
from app.dtos.integrations import IntegrationRead, IntegrationUpdate

router = APIRouter(tags=["auth"])


def _client_ip(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "unknown"


def _user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


def _is_secure_cookie(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    return settings.app_env.strip().lower() in {"prod", "production", "staging"}


def _set_session_cookie(response: Response, token: str, *, request: Request) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_DAYS * 24 * 3600,
        httponly=True,
        samesite="lax",
        secure=_is_secure_cookie(request),
        path="/",
    )


def _clear_session_cookie(response: Response, *, request: Request) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_secure_cookie(request),
    )


def _enforce_rate_limit(
    bucket: str,
    key: str,
    *,
    max_requests: int,
    window_seconds: int,
) -> None:
    retry_after = auth_rate_limiter.check(
        bucket,
        key,
        max_requests=max_requests,
        window_seconds=window_seconds,
    )
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Zu viele Anfragen. Bitte warte {retry_after} Sekunden "
                "und versuche es erneut."
            ),
            headers={"Retry-After": str(retry_after)},
        )


@router.post("/auth/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def register_user(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    service: AuthService = Depends(get_auth_service),
) -> UserRead:
    _enforce_rate_limit(
        "auth_register",
        _client_ip(request),
        max_requests=10,
        window_seconds=60,
    )
    try:
        user, token = service.register(
            payload,
            ip_address=_client_ip(request),
            user_agent=_user_agent(request),
        )
    except AuthConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    _set_session_cookie(response, token, request=request)
    return user


@router.post("/auth/login", response_model=UserRead)
def login_user(
    payload: LoginRequest,
    request: Request,
    response: Response,
    service: AuthService = Depends(get_auth_service),
) -> UserRead:
    _enforce_rate_limit(
        "auth_login",
        _client_ip(request),
        max_requests=15,
        window_seconds=60,
    )
    try:
        user, token = service.login(
            payload,
            ip_address=_client_ip(request),
            user_agent=_user_agent(request),
        )
    except AuthRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    _set_session_cookie(response, token, request=request)
    return user


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout_user(
    request: Request,
    response: Response,
    service: AuthService = Depends(get_auth_service),
) -> Response:
    service.logout(request.cookies.get(SESSION_COOKIE_NAME))
    _clear_session_cookie(response, request=request)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=response.headers)


@router.post("/auth/forgot-password", response_model=ForgotPasswordResponse)
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> ForgotPasswordResponse:
    _enforce_rate_limit(
        "auth_forgot",
        _client_ip(request),
        max_requests=6,
        window_seconds=60,
    )
    base_url = str(request.base_url).rstrip("/")
    try:
        return service.request_password_reset(payload, base_url=base_url)
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.post("/auth/reset-password", response_model=PasswordActionResponse)
def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> PasswordActionResponse:
    _enforce_rate_limit(
        "auth_reset",
        _client_ip(request),
        max_requests=10,
        window_seconds=60,
    )
    try:
        service.reset_password(payload)
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return PasswordActionResponse(
        message="Dein Passwort wurde erfolgreich zurückgesetzt. Du kannst dich jetzt anmelden."
    )


@router.post("/auth/change-password", response_model=PasswordActionResponse)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> PasswordActionResponse:
    _enforce_rate_limit(
        "auth_change_password",
        str(user.public_id),
        max_requests=10,
        window_seconds=60,
    )
    try:
        rotated_token = service.change_password(
            user,
            payload,
            current_session_token=request.cookies.get(SESSION_COOKIE_NAME),
            ip_address=_client_ip(request),
            user_agent=_user_agent(request),
        )
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _set_session_cookie(response, rotated_token, request=request)
    return PasswordActionResponse(
        message="Dein Passwort wurde erfolgreich geändert und andere Sitzungen wurden abgemeldet."
    )


@router.post("/auth/change-email", response_model=UserRead)
def change_email(
    payload: ChangeEmailRequest,
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> UserRead:
    _enforce_rate_limit(
        "auth_change_email",
        str(user.public_id),
        max_requests=10,
        window_seconds=60,
    )
    try:
        return service.change_email(user, payload)
    except AuthConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/auth/delete-account", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(
    payload: DeleteAccountRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> Response:
    _enforce_rate_limit(
        "auth_delete_account",
        str(user.public_id),
        max_requests=5,
        window_seconds=60,
    )
    try:
        service.delete_account(user, payload)
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _clear_session_cookie(response, request=request)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=response.headers)


@router.get("/auth/sessions", response_model=list[UserSessionRead])
def list_sessions(
    request: Request,
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> list[UserSessionRead]:
    return service.list_sessions(
        user,
        current_session_token=request.cookies.get(SESSION_COOKIE_NAME),
    )


@router.delete("/auth/sessions/{session_public_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_session(
    session_public_id: uuid.UUID,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> Response:
    try:
        was_current = service.revoke_session(
            user,
            session_public_id,
            current_session_token=request.cookies.get(SESSION_COOKIE_NAME),
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if was_current:
        _clear_session_cookie(response, request=request)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=response.headers)


@router.post("/auth/sessions/revoke-others", response_model=RevokeSessionsResponse)
def revoke_other_sessions(
    request: Request,
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> RevokeSessionsResponse:
    revoked_count = service.revoke_other_sessions(
        user,
        current_session_token=request.cookies.get(SESSION_COOKIE_NAME),
    )
    return RevokeSessionsResponse(
        revoked_count=revoked_count,
        message=(
            f"{revoked_count} andere aktive Sitzung(en) abgemeldet."
            if revoked_count > 0
            else "Keine weiteren aktiven Sitzungen vorhanden."
        ),
    )


@router.get("/auth/me", response_model=UserRead)
def get_me(user: User = Depends(get_current_user)) -> UserRead:
    return UserRead.model_validate(user)


@router.patch("/auth/me", response_model=UserRead)
def update_me(
    payload: ProfileUpdateRequest,
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> UserRead:
    try:
        return service.update_profile(user, payload)
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.get("/integrations", response_model=list[IntegrationRead])
def list_integrations(
    user: User = Depends(get_current_user),
    service: IntegrationService = Depends(get_integration_service),
) -> list[IntegrationRead]:
    return service.list_integrations(user)


@router.put("/integrations/{provider}", response_model=IntegrationRead)
def connect_integration(
    provider: str,
    payload: IntegrationUpdate,
    user: User = Depends(get_current_user),
    service: IntegrationService = Depends(get_integration_service),
) -> IntegrationRead:
    try:
        return service.upsert_integration(user, provider, payload)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/integrations/{provider}", status_code=status.HTTP_204_NO_CONTENT)
def disconnect_integration(
    provider: str,
    user: User = Depends(get_current_user),
    service: IntegrationService = Depends(get_integration_service),
) -> Response:
    try:
        service.disconnect_integration(user, provider)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
