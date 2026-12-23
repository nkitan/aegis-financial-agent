
import os
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from firebase_admin import auth, credentials
import firebase_admin
from core.config import settings
from models.user import User

# Initialize Firebase Admin SDK
# It's recommended to load credentials from a secure source, not hardcode them.
cred = credentials.Certificate(settings.GOOGLE_APPLICATION_CREDENTIALS)
firebase_admin.initialize_app(cred)

security = HTTPBearer(auto_error=False)


def _dev_auth_bypass_enabled() -> bool:
    return os.getenv("ALLOW_DEV_AUTH_BYPASS", "").strip().lower() in {"1", "true", "yes", "on"}


def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)) -> User:
    if credentials:
        try:
            token = credentials.credentials
            decoded_token = auth.verify_id_token(token)
            return User(
                uid=decoded_token["uid"],
                email=decoded_token["email"],
                display_name=decoded_token.get("name"),
                id_token=token,
            )
        except Exception:
            if not _dev_auth_bypass_enabled():
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid or expired authentication token",
                    headers={"WWW-Authenticate": "Bearer"},
                )
    elif not _dev_auth_bypass_enabled():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Explicit opt-in only for local development/hackathon demos.
    return User(
        uid="dev-user",
        email="test@user.com",
        display_name="Test User",
        id_token="dev-bypass-token",
    )
