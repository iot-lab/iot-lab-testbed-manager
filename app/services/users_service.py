# SPDX-FileCopyrightText: 2026 Inria
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Full user lifecycle: CRUD, activation flow, email/Sympa, SSH keys, groups."""

import hashlib
import json
import logging
import time
from pathlib import Path

from app.clients.ldap_client import LdapClient, LdapException
from app.clients.rest_client import RestClient
from app.core.config import Settings
from app.schemas.user import Group, User, UserState
from app.services.tokens_service import TokensService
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
) -> None:
    await send_template_email(
        settings.smtp_host,
        settings.smtp_port,
        settings.smtp_admin_email,
        subject,
        template,
        {"user": user, "apiurl": settings.web_api_url},
        to_address,
    )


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
    ):
        self._ldap = ldap_client
        self._settings = settings
        self._tokens = tokens if tokens is not None else TokensService(settings)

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
                self._revoke_tokens(mod_user.login or "", "Deactivation")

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
            self._ldap.delete_user(user, admin)
            logger.info("User %s deleted", user.login)
            self._revoke_tokens(user.login or "", "Deletion")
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

    async def reset_password(self, user: User) -> None:
        try:
            updated = self._ldap.reset_password(user)
            logger.info("Password of %s reset", updated.login)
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
