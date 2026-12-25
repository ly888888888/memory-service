from datetime import datetime, timedelta, timezone
from jose import jwt, JWTError
from fastapi import Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from app.config import settings

bearer = HTTPBearer(auto_error=False)

def create_token(user_id: str, tenant_id: str = "default") -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "tenant": tenant_id,
        "iat": now,
        "exp": now + timedelta(seconds=settings.jwt_expire_seconds),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)

class CurrentUser:
    def __init__(self, user_id: str, tenant_id: str = "default"):
        self.user_id = user_id
        self.tenant_id = tenant_id

def get_current_user(creds: HTTPAuthorizationCredentials = Depends(bearer)) -> CurrentUser:
    if settings.allow_anonymous and creds is None:
        return CurrentUser("user-001", "default")
    if creds is None:
        raise HTTPException(status_code=401, detail="missing token")
    try:
        p = jwt.decode(creds.credentials, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        user_id = p.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="invalid token: missing sub")
        return CurrentUser(user_id, p.get("tenant", "default"))
    except JWTError as e:
        raise HTTPException(status_code=401, detail=f"invalid token: {e}")