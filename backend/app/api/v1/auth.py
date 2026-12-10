from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.auth.service import (
    AuthConflictError,
    AuthError,
    AuthService,
    IntegrationRead,
    IntegrationUpdate,
    LoginRequest,
    ProfileUpdateRequest,
    RegisterRequest,
    SESSION_COOKIE_NAME,
    SESSION_TTL_DAYS,
    UserRead,
)
from app.db.models.intelligence_models import User
from app.db.session import get_db

router = APIRouter(tags=["auth"])


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_DAYS * 24 * 3600,
        httponly=True,
        samesite="lax",
        path="/",
    )


def get_auth_service(db: Session = Depends(get_db)) -> AuthService:
    return AuthService(db)


def get_current_user(
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> User:
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    user = service.get_user_by_session_token(raw_token)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Nicht angemeldet. Bitte zuerst einloggen.",
        )
    return user


@router.post("/auth/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def register_user(
    payload: RegisterRequest,
    response: Response,
    service: AuthService = Depends(get_auth_service),
) -> UserRead:
    try:
        user, token = service.register(payload)
    except AuthConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    _set_session_cookie(response, token)
    return user


@router.post("/auth/login", response_model=UserRead)
def login_user(
    payload: LoginRequest,
    response: Response,
    service: AuthService = Depends(get_auth_service),
) -> UserRead:
    try:
        user, token = service.login(payload)
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    _set_session_cookie(response, token)
    return user


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout_user(
    request: Request,
    response: Response,
    service: AuthService = Depends(get_auth_service),
) -> Response:
    service.logout(request.cookies.get(SESSION_COOKIE_NAME))
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=response.headers)


@router.get("/auth/me", response_model=UserRead)
def get_me(user: User = Depends(get_current_user)) -> UserRead:
    return UserRead.model_validate(user)


@router.patch("/auth/me", response_model=UserRead)
def update_me(
    payload: ProfileUpdateRequest,
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> UserRead:
    return service.update_profile(user, payload)


@router.get("/integrations", response_model=list[IntegrationRead])
def list_integrations(
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> list[IntegrationRead]:
    return service.list_integrations(user)


@router.put("/integrations/{provider}", response_model=IntegrationRead)
def connect_integration(
    provider: str,
    payload: IntegrationUpdate,
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> IntegrationRead:
    try:
        return service.upsert_integration(user, provider, payload)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/integrations/{provider}", status_code=status.HTTP_204_NO_CONTENT)
def disconnect_integration(
    provider: str,
    user: User = Depends(get_current_user),
    service: AuthService = Depends(get_auth_service),
) -> Response:
    try:
        service.disconnect_integration(user, provider)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
