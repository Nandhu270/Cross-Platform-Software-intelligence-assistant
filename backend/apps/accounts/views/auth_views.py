"""Authentication and password workflow API controllers."""

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.serializers.auth_serializers import (
    ChangePasswordSerializer,
    ForgotPasswordSerializer,
    LoginSerializer,
    RegisterSerializer,
    ResetPasswordSerializer,
)
from apps.accounts.serializers.user_serializers import UserProfileSerializer
from apps.accounts.services.auth_service import (
    authenticate_user,
    logout_user,
    register_user,
    rotate_refresh_token,
)
from apps.accounts.services.cookie_service import (
    clear_refresh_cookie,
    enforce_csrf,
    ensure_csrf,
    get_refresh_cookie,
    set_refresh_cookie,
)
from apps.accounts.services.password_service import (
    change_user_password,
    confirm_password_reset,
    request_password_reset,
)
from apps.accounts.throttling import LoginRateThrottle, PasswordResetRateThrottle


class CsrfTokenView(APIView):
    """Issue a CSRF cookie/token for cookie-backed auth operations."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        token = ensure_csrf(request)
        return Response({"csrf_token": token}, status=status.HTTP_200_OK)


class RegisterView(APIView):
    """Handle POST /api/auth/register/."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        tokens = register_user(
            email=data["email"],
            password=data["password"],
            full_name=data["full_name"],
            job_title=data.get("job_title", ""),
        )
        csrf_token = ensure_csrf(request)
        response = Response(
            {
                "user": UserProfileSerializer(tokens.user).data,
                "access": tokens.access_token,
                "csrf_token": csrf_token,
            },
            status=status.HTTP_201_CREATED,
        )
        set_refresh_cookie(
            response,
            tokens.refresh_token,
            max_age=(
                max(1, tokens.session_expires_at - int(timezone.now().timestamp()))
                if tokens.session_expires_at is not None
                else None
            ),
        )
        return response


class LoginView(APIView):
    """Handle POST /api/auth/login/ with login rate throttling."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [LoginRateThrottle]

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        tokens = authenticate_user(
            email=data["email"],
            password=data["password"],
            request=request,
        )
        csrf_token = ensure_csrf(request)
        response = Response(
            {
                "user": UserProfileSerializer(tokens.user).data,
                "access": tokens.access_token,
                "csrf_token": csrf_token,
            },
            status=status.HTTP_200_OK,
        )
        set_refresh_cookie(
            response,
            tokens.refresh_token,
            max_age=(
                max(1, tokens.session_expires_at - int(timezone.now().timestamp()))
                if tokens.session_expires_at is not None
                else None
            ),
        )
        return response


class RefreshView(APIView):
    """Handle POST /api/auth/refresh/ using the HttpOnly refresh cookie."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        enforce_csrf(request)
        raw_refresh = get_refresh_cookie(request)
        tokens = rotate_refresh_token(raw_refresh)
        csrf_token = ensure_csrf(request)
        response = Response(
            {
                "user": UserProfileSerializer(tokens.user).data,
                "access": tokens.access_token,
                "csrf_token": csrf_token,
            },
            status=status.HTTP_200_OK,
        )
        set_refresh_cookie(
            response,
            tokens.refresh_token,
            max_age=(
                max(1, tokens.session_expires_at - int(timezone.now().timestamp()))
                if tokens.session_expires_at is not None
                else None
            ),
        )
        return response


class LogoutView(APIView):
    """Handle POST /api/auth/logout/ by blacklisting and clearing the refresh cookie."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        enforce_csrf(request)
        raw_refresh = get_refresh_cookie(request)
        try:
            logout_user(raw_refresh)
        except Exception:
            # Always clear cookie client-side even when token is missing or expired.
            response = Response(
                {"detail": "Logged out."}, status=status.HTTP_200_OK
            )
            clear_refresh_cookie(response)
            raise

        response = Response(
            {"detail": "Logged out successfully."}, status=status.HTTP_200_OK
        )
        clear_refresh_cookie(response)
        return response


class ChangePasswordView(APIView):
    """Handle POST /api/auth/change-password/ for authenticated users."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = ChangePasswordSerializer(
            data=request.data, context={"user": request.user}
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        change_user_password(
            user=request.user,
            current_password=data["current_password"],
            new_password=data["new_password"],
        )
        return Response(
            {"detail": "Password updated successfully."}, status=status.HTTP_200_OK
        )


class ForgotPasswordView(APIView):
    """Handle POST /api/auth/forgot-password/ without leaking account existence."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [PasswordResetRateThrottle]

    def post(self, request):
        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        request_password_reset(email=serializer.validated_data["email"])
        return Response(
            {
                "detail": "If an account with that email exists, a password reset link has been sent."
            },
            status=status.HTTP_200_OK,
        )


class ResetPasswordView(APIView):
    """Handle POST /api/auth/reset-password/."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = ResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        confirm_password_reset(
            uidb64=data["uid"],
            token=data["token"],
            new_password=data["new_password"],
        )
        return Response(
            {"detail": "Password has been reset successfully."},
            status=status.HTTP_200_OK,
        )
