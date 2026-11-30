"""Authentication endpoints. Handlers validate input and delegate to AuthService."""

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import AppSettings, DbSession, enforce_ip_limit
from app.schemas.auth import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
)
from app.schemas.users import UserResponse
from app.services.auth import AuthService, TokenPair

router = APIRouter(prefix="/auth", tags=["auth"])
IPLimited = [Depends(enforce_ip_limit)]


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _token_response(pair: TokenPair) -> TokenResponse:
    return TokenResponse(
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        token_type=pair.token_type,
        expires_in=pair.expires_in,
    )


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=UserResponse,
    summary="Create a customer account",
    dependencies=IPLimited,
    responses={409: {"description": "Email already registered"}},
)
async def register(body: RegisterRequest, request: Request, session: DbSession, settings: AppSettings) -> UserResponse:
    user = await AuthService(session, settings).register(
        email=body.email,
        full_name=body.full_name,
        password=body.password,
        ip=_client_ip(request),
    )
    return UserResponse.model_validate(user)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Exchange email and password for tokens",
    dependencies=IPLimited,
    responses={401: {"description": "Invalid credentials or account locked"}},
)
async def login(body: LoginRequest, request: Request, session: DbSession, settings: AppSettings) -> TokenResponse:
    pair = await AuthService(session, settings).login(
        email=body.email, password=body.password, ip=_client_ip(request)
    )
    return _token_response(pair)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Rotate a refresh token",
    responses={401: {"description": "Token invalid, expired, or already used"}},
)
async def refresh(body: RefreshRequest, request: Request, session: DbSession, settings: AppSettings) -> TokenResponse:
    pair = await AuthService(session, settings).refresh(refresh_token=body.refresh_token, ip=_client_ip(request))
    return _token_response(pair)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="End the session for a refresh token",
)
async def logout(body: LogoutRequest, request: Request, session: DbSession, settings: AppSettings) -> Response:
    await AuthService(session, settings).logout(refresh_token=body.refresh_token, ip=_client_ip(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
