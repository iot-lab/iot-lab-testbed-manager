from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from app.clients.ldap_client import LdapClient, LdapException
from app.core.deps import get_ldap_client
from app.schemas.user import User

_basic = HTTPBasic()


def get_current_user(
    credentials: HTTPBasicCredentials = Depends(_basic),
    ldap_client: LdapClient = Depends(get_ldap_client),
) -> User:
    login = credentials.username
    password = credentials.password

    if login != login.lower():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )

    try:
        resolved = ldap_client.resolve_login(login)
        ldap_client.bind_user(resolved, password)
        return ldap_client.get_user(resolved)
    except LdapException:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )


def get_admin_user(
    current_user: User = Depends(get_current_user),
    ldap_client: LdapClient = Depends(get_ldap_client),
) -> User:
    try:
        if not ldap_client.is_user_admin(current_user.login or ""):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin role required",
            )
    except LdapException as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        )
    return current_user
