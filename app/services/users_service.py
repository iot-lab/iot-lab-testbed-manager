# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Full user lifecycle: CRUD, activation flow, email/Sympa, SSH keys, groups."""

import hashlib
import hmac
import json
import logging
import re
import time
from pathlib import Path
from urllib.parse import urlencode

from starlette.concurrency import run_in_threadpool

from app.clients.ldap_client import (
    LDAP_UNAVAILABLE_ERRORS,
    LdapClient,
    LdapException,
    LdapUnavailableError,
)
from app.clients.oar_client import OarClient
from app.clients.rest_client import RestClient
from app.core.config import Settings
from app.core.rate_limit import RESET_REQUEST_BY_ACCOUNT, RESET_TABLE_FULL
from app.schemas.user import Group, User, UserState
from app.services.tokens_service import TokensService
from app.services.user_jobs import delete_user_jobs
from app.utils.mail import send_email, send_template_email

logger = logging.getLogger(__name__)

# ─── activation file helpers ─────────────────────────────────────────────────


def _users_dir(settings: Settings) -> Path:
    d = Path(settings.experiments_home_path) / "users"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save_activation_file(settings: Settings, user: User) -> str:
    """Save pending user to a SHA-256-hashed activation file. Returns the hash."""
    data = user.model_dump(exclude_none=True)
    if user.password:
        data["password"] = user.password
    raw = json.dumps(data, sort_keys=True)
    sha256 = hashlib.sha256(raw.encode()).hexdigest()
    path = _users_dir(settings) / f"{sha256}.json"
    path.write_text(raw)
    return sha256


def _load_activation_file(settings: Settings, sha256: str) -> User:
    path = _users_dir(settings) / f"{sha256}.json"
    if not path.is_file():
        raise FileNotFoundError("User activation hash value doesn't exist")
    data = json.loads(path.read_text())
    path.unlink()
    return User.model_validate(data)


def _purge_expired_activation_files(
    settings: Settings, max_age_seconds: int = 86400
) -> None:
    threshold = time.time() - max_age_seconds
    purged = 0
    for f in _users_dir(settings).iterdir():
        if f.stat().st_mtime < threshold:
            f.unlink(missing_ok=True)
            purged += 1
    logger.info("Purged %d expired activation file(s)", purged)


# ─── email helpers ────────────────────────────────────────────────────────────


async def _send(settings: Settings, subject: str, body: str, to_address: str) -> None:
    await send_email(
        settings.smtp_host,
        settings.smtp_port,
        settings.smtp_admin_email,
        subject,
        body,
        to_address,
    )


async def _send_tmpl(
    settings: Settings,
    subject: str,
    template: str,
    user: User,
    to_address: str,
    extra: dict | None = None,
) -> None:
    await send_template_email(
        settings.smtp_host,
        settings.smtp_port,
        settings.smtp_admin_email,
        subject,
        template,
        {"user": user, "apiurl": settings.web_api_url, **(extra or {})},
        to_address,
    )


# ─── password reset links ─────────────────────────────────────────────────────

# Validity of a password reset link, seconds
RESET_LINK_SECONDS = 30 * 60
# Page of the web portal opened by the link, under the web URL
RESET_LINK_PATH = "/testbed/reset-password"
# Logins accepted by the reset routes: those of the accounts (old ones
# included), never a character that changes an LDAP DN
RESET_LOGIN_PATTERN = r"^[0-9A-Za-z][0-9A-Za-z_.-]{0,63}$"


class ResetDisabledError(Exception):
    """No LDAP service password to derive the key of the codes from"""


class InvalidResetCodeError(Exception):
    """Wrong, expired or used reset code"""


def reset_key(ldap_password: str) -> bytes:
    """Key of the reset codes, derived from the password of the LDAP
    service account (ldap_user_web_password): a secret the testbed manager
    already has. Changing that password invalidates the links sent."""
    return hmac.new(
        ldap_password.encode(), b"iotlab-password-reset", hashlib.sha256
    ).digest()


def reset_code(
    ldap_password: str, login: str, expires: int, hashes: list[bytes]
) -> str:
    """HMAC-SHA256 of the login, the expiry and the current password hashes
    of the account: a code is refused once the password changed."""
    message = b"\n".join([login.encode(), str(expires).encode(), *sorted(hashes)])
    return hmac.new(reset_key(ldap_password), message, hashlib.sha256).hexdigest()


def _within_budget(key: str) -> bool:
    """Count a reset request in the budget of an account; False (no mail)
    over it or when the table is full"""
    decision = RESET_REQUEST_BY_ACCOUNT.acquire(key)
    if decision.full:
        RESET_TABLE_FULL.warn("Password reset requests: account table full, no mail")
    elif not decision.allowed:
        logger.info("Password reset request over the budget of an account")
    return decision.allowed


def reset_link(web_url: str, login: str, expires: int, code: str) -> str:
    """Link of the mail: the values in the fragment, which the browser
    sends to no server (web server logs, analytics of the page)"""
    fragment = urlencode({"login": login, "expires": expires, "code": code})
    return f"{web_url.rstrip('/')}{RESET_LINK_PATH}#{fragment}"


# ─── logging helpers ──────────────────────────────────────────────────────────

# Long enough for any identity field, short enough for the motivations text
_CHANGE_VALUE_MAX = 60


def _change_value(value: object) -> str:
    if isinstance(value, (set, frozenset)):
        value = sorted(value)
    text = repr(value)
    if len(text) > _CHANGE_VALUE_MAX:
        text = text[:_CHANGE_VALUE_MAX] + "..."
    return text


def _user_changes(old_user: User, mod_user: User) -> str:
    """Fields set in `mod_user` that differ from `old_user`, as old -> new.

    The password and SSH keys are left out, they have their own log lines.
    """
    changes = [
        f"{field} {_change_value(getattr(old_user, field, None))} -> "
        f"{_change_value(value)}"
        for field, value in sorted(
            mod_user.model_dump(
                exclude_none=True, exclude={"login", "password", "sshkeys"}
            ).items()
        )
        if getattr(old_user, field, None) != value
    ]
    return ", ".join(changes) or "no change"


# ─── service class ────────────────────────────────────────────────────────────


class TokensRevocationError(RuntimeError):
    """The account was changed but its tokens are still valid"""


class UsersService:
    def __init__(
        self,
        ldap_client: LdapClient,
        settings: Settings,
        tokens: TokensService | None = None,
        oar_client: OarClient | None = None,
    ):
        self._ldap = ldap_client
        self._settings = settings
        self._tokens = tokens if tokens is not None else TokensService(settings)
        self._oar_client = oar_client

    @property
    def _oar(self) -> OarClient:
        """OAR client, created at its first use (most operations need none)"""
        if self._oar_client is None:
            self._oar_client = OarClient(self._settings)
        return self._oar_client

    async def _delete_jobs(self, login: str, reason: str) -> int:
        """Delete the waiting and running jobs of a user leaving the
        testbed: its nodes are freed. Never raises (errors logged)."""
        return await delete_user_jobs(self._oar, login, reason)

    def _revoke_tokens(self, login: str, change: str) -> None:
        """Revoke every token and session of a user after a password change,
        a deactivation or a deletion. A failure is an error of the whole
        operation: a changed password must not leave its tokens valid."""
        try:
            count = self._tokens.revoke_all(login)
        except OSError as exc:
            logger.error(
                "%s of %s done but its tokens are NOT revoked: %s;"
                " remove its %s by hand",
                change,
                login,
                exc,
                self._settings.tokens_file,
            )
            raise TokensRevocationError(
                f"{change} done, but the tokens of {login} could not be revoked:"
                " an admin must remove them"
            ) from exc
        if count:
            logger.info("%d token(s) of %s revoked (%s)", count, login, change)

    def _account_id(self, login: str) -> int | None:
        """Tenant of the streamed measures of a user, None if unknown"""
        if not self._settings.streaming_admin_url:
            return None
        try:
            return self._ldap.get_uid_number(login)
        except Exception:
            logger.warning("uidNumber of %s not found", login, exc_info=True)
            return None

    async def _delete_streamed_data(self, login: str, account_id: int | None) -> None:
        """Delete the streamed measures of a user (streaming proxy admin API).

        Best effort: the database retention removes them anyway.
        """
        if not self._settings.streaming_admin_url or account_id is None:
            return
        try:
            await RestClient(self._settings.streaming_admin_url).delete(
                f"users/{account_id}",
                headers={
                    "Authorization": f"Bearer {self._settings.streaming_admin_token}"
                },
            )
            logger.info("Streamed measures of %s deleted", login)
        except Exception:
            logger.warning(
                "Streamed measures deletion of %s failed", login, exc_info=True
            )

    # ─── users ─────────────────────────────────────────────────────────────

    def get_users(
        self,
        status: str | None = None,
        group: str | None = None,
        search: str | None = None,
    ) -> list[User]:
        try:
            return self._ldap.get_users(status, group, search)
        except LdapException as exc:
            raise RuntimeError("Get users error") from exc

    def get_user(self, user_login: str) -> User:
        try:
            return self._ldap.get_user(user_login)
        except LdapException as exc:
            raise FileNotFoundError(f"User doesn't exist: {user_login}") from exc

    async def create_user(
        self,
        user: User,
        mailing_list: bool = False,
        send_admin_email: bool = False,
    ) -> User:
        user.validate_fields()
        if self._ldap.is_user_exist(
            user.firstName or "", user.lastName or "", user.email or ""
        ):
            raise ValueError("User already exist")

        if user.is_active:
            created = self._ldap.add_user(user)
            logger.info("User %s created (active)", created.login)
            if send_admin_email:
                await _send_tmpl(
                    self._settings,
                    "FIT IoT-LAB account creation",
                    "registration-admin-creation.vm",
                    created,
                    "admin@iot-lab.info",
                )
            if mailing_list:
                await _send(
                    self._settings,
                    f"ADD iot-lab-users {user.email} {user.firstName} {user.lastName}",
                    "",
                    "sympa@inria.fr",
                )
        else:
            sha256 = _save_activation_file(self._settings, user)
            user.sha256hash = sha256
            created = user
            logger.info("Registration pending email validation for %s", user.email)
            await _send_tmpl(
                self._settings,
                "FIT IoT-LAB account email validation",
                "registration-user-email-validation.vm",
                created,
                created.email or "",
            )
            await _send_tmpl(
                self._settings,
                "FIT IoT-LAB account subscription",
                "registration-admin-subscription.vm",
                created,
                "admin@iot-lab.info",
            )
        return created

    async def activate_user(self, sha256: str) -> None:
        user = _load_activation_file(self._settings, sha256)
        user_provided_password = bool(user.password)
        user.status = "active"
        try:
            created = self._ldap.add_user(user)
            logger.info("User %s activated", created.login)
            tmpl = (
                "registration-user-activation-provided-password.vm"
                if user_provided_password
                else "registration-user-activation.vm"
            )
            await _send_tmpl(
                self._settings,
                "FIT IoT-LAB account activation",
                tmpl,
                created,
                created.email or "",
            )
            await _send_tmpl(
                self._settings,
                "FIT IoT-LAB account activation",
                "registration-admin-activation.vm",
                created,
                "admin@iot-lab.info",
            )
            await _send(
                self._settings,
                f"ADD iot-lab-users {created.email} "
                f"{created.firstName} {created.lastName}",
                "",
                "sympa@inria.fr",
            )
        except (LdapException, Exception) as exc:
            raise RuntimeError("User activation error") from exc

    async def create_users_bulk(self, users: list[User]) -> list[User]:
        created_list = []
        mail_body = "User accounts list:\n\n"
        try:
            for user in users:
                user.validate_fields()
                if self._ldap.is_user_exist(
                    user.firstName or "", user.lastName or "", user.email or ""
                ):
                    raise ValueError("User already exist")
                created = self._ldap.add_user(user)
                logger.info("User %s created (bulk)", created.login)
                mail_body += (
                    f"login: {user.login} has been created "
                    f"with password: {user.password}\n"
                )
                created_list.append(created)
            await _send(
                self._settings,
                "FIT IoT-LAB accounts creation",
                mail_body,
                "admin@iot-lab.info",
            )
        except (LdapException, Exception) as exc:
            raise RuntimeError("Create users error") from exc
        return created_list

    async def modify_user(self, mod_user: User, by: str | None = None) -> None:
        """Apply the fields set in `mod_user`; `by` is the login of the author."""
        try:
            mod_user.validate_fields()
            old_user = self._ldap.get_user(mod_user.login or "")
            self._ldap.modify_user(mod_user)
            logger.info(
                "User %s modified by %s: %s",
                mod_user.login,
                by or mod_user.login,
                _user_changes(old_user, mod_user),
            )
            if mod_user.status == UserState.inactive.value:
                try:
                    self._revoke_tokens(mod_user.login or "", "Deactivation")
                finally:
                    await self._delete_jobs(mod_user.login or "", "deactivation")

            last = mod_user.lastName or old_user.lastName or ""
            first = mod_user.firstName or old_user.firstName or ""

            # Mailing list: email changed
            if mod_user.email and mod_user.email != old_user.email:
                await _send(
                    self._settings,
                    f"DEL iot-lab-users {old_user.email}",
                    "",
                    "sympa@inria.fr",
                )
                await _send(
                    self._settings,
                    f"ADD iot-lab-users {mod_user.email} {first} {last}",
                    "",
                    "sympa@inria.fr",
                )

            email = mod_user.email or old_user.email or ""
            # Activation/deactivation
            if mod_user.status and mod_user.status != old_user.status:
                if mod_user.status == "active":
                    await _send(
                        self._settings,
                        f"ADD iot-lab-users {email} {first} {last}",
                        "",
                        "sympa@inria.fr",
                    )
                elif mod_user.status == "inactive":
                    await _send(
                        self._settings,
                        f"DEL iot-lab-users {email}",
                        "",
                        "sympa@inria.fr",
                    )
        except TokensRevocationError:
            raise
        except (LdapException, Exception) as exc:
            raise RuntimeError("Modify user error") from exc

    async def delete_user(
        self, user: User, admin: bool = False, mailing_list: bool = False
    ) -> None:
        try:
            old_user = self._ldap.get_user(user.login or "")
            account_id = self._account_id(user.login or "")
            if admin:
                # before the LDAP deletion: OAR deletes a job as its owner,
                # an account it must still resolve
                await self._delete_jobs(user.login or "", "deletion by an admin")
            self._ldap.delete_user(user, admin)
            logger.info("User %s deleted", user.login)
            try:
                self._revoke_tokens(user.login or "", "Deletion")
            finally:
                if not admin:
                    await self._delete_jobs(user.login or "", "account deletion")
            await self._delete_streamed_data(user.login or "", account_id)
            email = old_user.email or ""
            if not email.endswith("@iot-lab.info") and mailing_list:
                await _send(
                    self._settings,
                    f"DEL iot-lab-users {email}",
                    "",
                    "sympa@inria.fr",
                )
        except TokensRevocationError:
            raise
        except (LdapException, Exception) as exc:
            raise RuntimeError("Delete user error") from exc

    def is_admin(self, user: User) -> bool:
        try:
            return self._ldap.is_user_admin(user.login or "")
        except LdapException as exc:
            raise RuntimeError("Is admin error") from exc

    # ─── SSH keys ──────────────────────────────────────────────────────────

    def get_ssh_keys(self, user_login: str) -> User:
        try:
            return self._ldap.get_user_ssh_key(user_login)
        except LdapException as exc:
            raise RuntimeError("Get ssh keys error") from exc

    def set_ssh_keys(self, user: User) -> None:
        try:
            self._ldap.modify_user_ssh_key(user)
            keys = len(user.sshkeys or [])
            logger.info("SSH keys of %s updated (%d key(s))", user.login, keys)
        except LdapException as exc:
            raise RuntimeError("Set ssh keys error") from exc

    def delete_ssh_key(self, user_login: str, key_index: int) -> None:
        user = self.get_ssh_keys(user_login)
        user.login = user_login
        keys = list(user.sshkeys or [])
        if key_index < 0 or key_index >= len(keys):
            raise IndexError("Bad ssh key index error")
        del keys[key_index]
        user.sshkeys = keys
        self.set_ssh_keys(user)

    # ─── passwords ─────────────────────────────────────────────────────────

    def set_password(
        self, user_login: str, old_password: str, new_password: str, confirm: str
    ) -> None:
        if not new_password or new_password != confirm:
            raise ValueError("old and new password mismatch")
        user = User(login=user_login)
        user.password = new_password
        user.validate_fields()
        try:
            self._ldap.modify_password(user, old_password)
            logger.info("Password of %s changed", user_login)
        except LdapException as exc:
            raise RuntimeError("Set password error") from exc
        self._revoke_tokens(user_login, "Password change")

    async def request_password_reset(
        self, email: str | None = None, login: str | None = None
    ) -> None:
        """Mail a password reset link to an active account, found by its
        email or its login. Nothing is changed and nothing tells the caller
        whether the account exists: an unknown or inactive account, or a
        failure, is only logged.

        The budget of the account counts the identifier asked (email or
        login), and for a request by email the login found too, so that the
        email and the login of an account share one budget. Over the budget,
        or with a full table: no mail, nothing else changes."""
        secret = self._settings.ldap_user_web_password
        if not secret:
            raise ResetDisabledError("Password reset disabled")
        if not _within_budget((email or login or "").strip().lower()):
            return
        try:
            if login:
                if not re.match(RESET_LOGIN_PATTERN, login):
                    logger.info("Password reset requested for an invalid login")
                    return
                user: User | None = await run_in_threadpool(self._ldap.get_user, login)
            else:
                user = await run_in_threadpool(
                    self._ldap.get_user_by_email, email or ""
                )
        except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS):
            logger.warning("Password reset request failed", exc_info=True)
            return
        except LdapException:
            user = None
        except Exception:
            logger.warning("Password reset request failed", exc_info=True)
            return
        if user is None or not user.login or not user.email:
            logger.info("Password reset requested for an unknown account")
            return
        if not user.is_active:
            logger.info("Password reset requested for inactive %s", user.login)
            return
        if not login and not _within_budget(user.login.lower()):
            return
        try:
            hashes = await run_in_threadpool(self._ldap.get_password_hashes, user.login)
            if not hashes:
                logger.warning(
                    "Password reset of %s: no password hash, no link", user.login
                )
                return
            expires = int(time.time()) + RESET_LINK_SECONDS
            code = reset_code(secret, user.login, expires, hashes)
            await _send_tmpl(
                self._settings,
                "FIT IoT-LAB password reset",
                "reset-user-password-link.vm",
                user,
                user.email,
                {
                    "link": reset_link(
                        self._settings.web_api_url, user.login, expires, code
                    ),
                    "minutes": RESET_LINK_SECONDS // 60,
                },
            )
            logger.info("Password reset link sent to %s", user.login)
        except Exception:
            logger.warning(
                "Password reset link of %s not sent", user.login, exc_info=True
            )

    async def confirm_password_reset(
        self, login: str, expires: int, code: str, password: str
    ) -> None:
        """Set the password of the account of a valid reset code.

        InvalidResetCodeError for a wrong, expired or used code, an unknown
        or inactive account (one message for all); ValueError for a
        password that breaks the rules."""
        secret = self._settings.ldap_user_web_password
        if not secret:
            raise ResetDisabledError("Password reset disabled")
        now = int(time.time())
        if (
            not re.match(RESET_LOGIN_PATTERN, login or "")
            or expires < now
            or expires > now + RESET_LINK_SECONDS
        ):
            raise InvalidResetCodeError("Invalid or expired reset link")
        try:
            user = self._ldap.get_user(login)
            hashes = self._ldap.get_password_hashes(login)
        except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS) as exc:
            raise RuntimeError("Reset password error") from exc
        except LdapException as exc:
            raise InvalidResetCodeError("Invalid or expired reset link") from exc
        if not hashes:
            logger.warning("Password reset of %s: no password hash", login)
            raise InvalidResetCodeError("Invalid or expired reset link")
        expected = reset_code(secret, login, expires, hashes)
        if not hmac.compare_digest(expected.encode(), (code or "").encode()):
            raise InvalidResetCodeError("Invalid or expired reset link")
        if not user.is_active:
            raise InvalidResetCodeError("Invalid or expired reset link")
        if not password:
            raise ValueError("Missing password")
        # The rules of the password change
        User(password=password).validate_fields()
        try:
            self._ldap.replace_password(login, hashes, password)
        except (LdapUnavailableError, *LDAP_UNAVAILABLE_ERRORS) as exc:
            raise RuntimeError("Reset password error") from exc
        except LdapException as exc:
            # The password changed between the check and the modify
            raise InvalidResetCodeError("Invalid or expired reset link") from exc
        logger.info("Password of %s reset by email link", login)
        # A reset password must not leave the tokens and sessions of the
        # old one valid; a failure fails the reset (TokensRevocationError)
        self._revoke_tokens(login, "Password reset")
        try:
            await _send_tmpl(
                self._settings,
                "FIT IoT-LAB password changed",
                "reset-user-password-changed.vm",
                user,
                user.email or "",
            )
        except Exception:
            logger.warning(
                "Password change notice of %s not sent", login, exc_info=True
            )

    async def reset_password(self, user: User) -> None:
        """Admin reset: a generated password, mailed to the account"""
        try:
            updated = self._ldap.reset_password(user)
            logger.info("Password of %s reset by an admin", updated.login)
            self._revoke_tokens(updated.login or "", "Password reset")
            await _send_tmpl(
                self._settings,
                "FIT IoT-LAB account password reset",
                "reset-user-password.vm",
                updated,
                updated.email or "",
            )
        except TokensRevocationError:
            raise
        except (LdapException, Exception) as exc:
            raise RuntimeError("Reset password error") from exc

    # ─── groups ────────────────────────────────────────────────────────────

    def get_groups(self) -> list[Group]:
        try:
            return self._ldap.get_groups()
        except LdapException as exc:
            raise RuntimeError("Get groups error") from exc

    def create_group(self, group: Group) -> Group:
        group.validate_fields()
        try:
            created = self._ldap.add_group(group)
            logger.info("Group %s created", group.name)
            return created
        except LdapException as exc:
            raise RuntimeError("Add group error") from exc

    def delete_group(self, group: Group) -> None:
        group.validate_fields()
        try:
            self._ldap.delete_group(group)
            logger.info("Group %s deleted", group.name)
        except LdapException as exc:
            raise RuntimeError("Delete group error") from exc

    # ─── bulk email ────────────────────────────────────────────────────────

    async def send_users_email(
        self, recipients: list[str], subject: str, body: str
    ) -> None:
        for recipient in recipients:
            await _send(self._settings, subject, body, recipient)

    # ─── maintenance ───────────────────────────────────────────────────────

    def purge_expired_activation_files(self) -> None:
        _purge_expired_activation_files(self._settings)
