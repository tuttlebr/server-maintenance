import ipaddress
import re
from datetime import datetime
from typing import Literal

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import load_ssh_public_key
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


HOSTNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
ADDRESS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,252}$")
LINUX_NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
GROUPS_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}(,[a-z_][a-z0-9_-]{0,31})*$")
SAFE_TEXT_RE = re.compile(r"^[^{}<>\r\n$`|;]{1,120}$")
DeviceTransport = Literal["ssh", "reachy_daemon"]
ALLOWED_SHELLS = {
    "/bin/bash",
    "/bin/sh",
    "/bin/zsh",
    "/usr/bin/bash",
    "/usr/bin/zsh",
    "/usr/sbin/nologin",
    "/bin/false",
}
JINJA_MARKERS = ("{{", "}}", "{%", "%}", "{#", "#}")


def _strip(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip()


def _validate_hostname(value: str) -> str:
    value = value.strip()
    if not HOSTNAME_RE.fullmatch(value) or "," in value:
        raise ValueError("hostnames may only contain letters, numbers, dots, underscores, and hyphens")
    return value


def _validate_linux_name(value: str) -> str:
    value = value.strip()
    if not LINUX_NAME_RE.fullmatch(value):
        raise ValueError("must be a safe Linux account name")
    return value


def _validate_optional_linux_name(value: str | None) -> str | None:
    value = _strip(value)
    if not value:
        return None
    return _validate_linux_name(value)


def _validate_ansible_string(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    if not value:
        return value
    if len(value) > 1024:
        raise ValueError(f"{field_name} is too long")
    if "\x00" in value or "\r" in value or "\n" in value:
        raise ValueError(f"{field_name} contains unsupported control characters")
    if any(marker in value for marker in JINJA_MARKERS):
        raise ValueError(f"{field_name} must not contain Ansible template expressions")
    return value


def _validate_account_password(value: str | None, field_name: str) -> str | None:
    value = _validate_ansible_string(value, field_name)
    if value and len(value) < 12:
        raise ValueError(f"{field_name} must be at least 12 characters")
    return value


def _validate_device_targeting(device_ids: list[int] | None, all_devices: bool) -> None:
    if all_devices and device_ids:
        raise ValueError("provide either device_ids or all_devices, not both")
    if not all_devices and not device_ids:
        raise ValueError("select at least one device or set all_devices=true")


# Auth
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


# Devices (v2 public contract)
class DeviceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=253)
    endpoint: str
    transport: DeviceTransport = "ssh"
    ssh_user: str | None = None
    ssh_password: str | None = None
    become_password: str | None = None
    bootstrap_password: str | None = None
    passwordless_ssh: bool = True
    daemon_port: int | None = Field(default=None, ge=1, le=65535)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _validate_hostname(value)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        value = value.strip()
        if not ADDRESS_RE.fullmatch(value):
            raise ValueError("endpoint contains unsupported characters")
        return value

    @field_validator("ssh_user")
    @classmethod
    def validate_ssh_user(cls, value: str | None) -> str | None:
        return _validate_optional_linux_name(value)

    @field_validator("ssh_password", "become_password", "bootstrap_password")
    @classmethod
    def validate_connection_secrets(cls, value: str | None, info) -> str | None:
        return _validate_ansible_string(value, info.field_name)

    @model_validator(mode="after")
    def validate_transport_requirements(self):
        if self.transport == "ssh" and not self.ssh_user:
            raise ValueError("ssh_user is required for SSH devices")
        if self.transport == "ssh" and not self.passwordless_ssh and not self.ssh_password:
            raise ValueError("ssh_password is required when passwordless_ssh is false")
        if self.transport == "reachy_daemon" and self.daemon_port is None:
            self.daemon_port = 8000
        return self


class DeviceUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    endpoint: str | None = None
    ssh_user: str | None = None
    ssh_password: str | None = None
    become_password: str | None = None
    passwordless_ssh: bool | None = None
    daemon_port: int | None = Field(default=None, ge=1, le=65535)
    maintenance_mode: Literal["unknown", "standalone", "kubernetes"] | None = None
    kubernetes_context: str | None = Field(default=None, max_length=253)
    kubernetes_node_name: str | None = Field(default=None, max_length=253)

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, value):
        if value is not None and not value.strip():
            raise ValueError("display name must not be blank")
        return value.strip() if value is not None else None

    @field_validator("kubernetes_context", "kubernetes_node_name")
    @classmethod
    def validate_cluster_identity(cls, value):
        if value and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,252}", value):
            raise ValueError("cluster context and node name contain unsupported characters")
        return value

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str | None) -> str | None:
        value = _strip(value)
        if value is not None and not ADDRESS_RE.fullmatch(value):
            raise ValueError("endpoint contains unsupported characters")
        return value

    @field_validator("ssh_user")
    @classmethod
    def validate_ssh_user(cls, value: str | None) -> str | None:
        return _validate_optional_linux_name(value)

    @field_validator("ssh_password", "become_password")
    @classmethod
    def validate_connection_secrets(cls, value: str | None, info) -> str | None:
        return _validate_ansible_string(value, info.field_name)


class DeviceAnnotationsUpdate(BaseModel):
    annotations: dict[str, str] = Field(default_factory=dict)

    @field_validator("annotations")
    @classmethod
    def validate_annotations(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 50:
            raise ValueError("a device may have at most 50 manual attributes")
        cleaned: dict[str, str] = {}
        for raw_key, raw_value in value.items():
            key = str(raw_key).strip()
            item = str(raw_value).strip()
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _./-]{0,79}", key):
                raise ValueError(f"unsupported attribute name: {key or '<empty>'}")
            if not item:
                continue
            if len(item) > 500 or "\x00" in item:
                raise ValueError(f"attribute {key} is too long or contains unsupported characters")
            cleaned[key] = item
        return cleaned


class DeviceResponse(BaseModel):
    id: int
    name: str
    inventory_name: str
    endpoint: str
    transport: str
    ssh_user: str | None = None
    passwordless_ssh: bool = True
    daemon_port: int | None = None
    kind: str
    vendor: str | None = None
    model: str | None = None
    architecture: str | None = None
    os_family: str | None = None
    os_version: str | None = None
    status: str
    capabilities: list[str] = Field(default_factory=list)
    facts: dict = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    memory_gb: int | None = None
    gpu_model: str | None = None
    driver_version: str | None = None
    cuda_version: str | None = None
    nic_type: str | None = None
    nic_speed: str | None = None
    disk_root_percent: int | None = None
    disk_data_percent: int | None = None
    reboot_required: bool = False
    last_seen: datetime | None = None
    discovered_at: datetime | None = None
    created_at: datetime | None = None
    maintenance_mode: str = "unknown"
    kubernetes_context: str | None = None
    kubernetes_node_name: str | None = None
    facts_stale: bool = True
    recovery_required: bool = False
    recovery_reason: str | None = None


class ContextDocumentResponse(BaseModel):
    id: int
    title: str
    original_filename: str
    content_type: str
    size_bytes: int
    sha256: str
    device_id: int | None = None
    device_name: str | None = None
    uploaded_by: str
    created_at: datetime


class SkippedContextSection(BaseModel):
    chunk: int
    source: str
    heading: str
    reason: str


class ContextStatusResponse(BaseModel):
    parser_enabled: bool = False
    upload_max_bytes: int = 10 * 1024 * 1024
    parser_max_pages: int = 20
    parser_timeout_seconds: float = 100
    record_count: int | None = None
    document_count: int = 0
    annotated_device_count: int = 0
    running: bool = False
    phase: str = "idle"
    message: str = ""
    progress: int = 0
    total: int = 0
    started_at: str | None = None
    completed_at: str | None = None
    last_indexed_at: str | None = None
    error: str | None = None
    skipped_count: int = 0
    skipped_sections: list[SkippedContextSection] = Field(default_factory=list)


class DiscoveryResponse(BaseModel):
    reachable: bool
    trust_required: bool = False
    fingerprint: str | None = None
    kind: str = "generic"
    vendor: str | None = None
    model: str | None = None
    architecture: str | None = None
    os_family: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    detail: str


class DeviceKeyApproval(BaseModel):
    fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")


class DeviceEnrollmentRequest(BaseModel):
    device: DeviceCreate
    approval: DeviceKeyApproval | None = None


class DeviceSshEnrollmentRequest(BaseModel):
    ssh_user: str
    ssh_password: str | None = None
    become_password: str | None = None
    bootstrap_password: str | None = None
    passwordless_ssh: bool = True
    approval: DeviceKeyApproval

    @field_validator("ssh_user")
    @classmethod
    def validate_ssh_user(cls, value: str) -> str:
        return _validate_linux_name(value)

    @field_validator("ssh_password", "become_password", "bootstrap_password")
    @classmethod
    def validate_connection_secrets(cls, value: str | None, info) -> str | None:
        return _validate_ansible_string(value, info.field_name)

    @model_validator(mode="after")
    def validate_authentication(self):
        if not self.passwordless_ssh and not self.ssh_password:
            raise ValueError("ssh_password is required when passwordless_ssh is false")
        return self


class OperationResponse(BaseModel):
    id: str
    label: str
    description: str
    category: str
    risk: str
    confirmation: str
    icon: str
    supports_batch_size: bool = False
    eligible_device_ids: list[int]
    eligible_count: int
    excluded_devices: list[dict] = Field(default_factory=list)


class OperationRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_ids: list[int] = Field(min_length=1, max_length=200)
    request_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")
    preview_job_id: str | None = Field(default=None, pattern=r"^[0-9a-f-]{36}$")
    allow_package_removals: bool = Field(default=False, strict=True)
    confirmation: str | None = None
    batch_size: int | None = Field(default=None, strict=True, ge=1)
    discovery_subnet: str | None = Field(default=None, max_length=32)

    @field_validator("discovery_subnet")
    @classmethod
    def validate_discovery_subnet(cls, value):
        if not value or not value.strip():
            return None
        network = ipaddress.ip_network(value.strip(), strict=True)
        if network.version != 4 or network.num_addresses > 256:
            raise ValueError("Use an IPv4 subnet with at most 256 addresses (/24 or smaller).")
        return str(network)

    @field_validator("device_ids")
    @classmethod
    def validate_device_ids(cls, value: list[int]) -> list[int]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def validate_batch_size(self):
        if self.batch_size is not None and self.batch_size > len(self.device_ids):
            raise ValueError("Batch size cannot exceed the number of selected devices")
        return self


# Users
class AccountFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: str | None = None
    email: str | None = None
    groups: str | None = None
    shell: str | None = None
    grant_sudo: bool | None = Field(default=None, strict=True)
    public_key: str | None = Field(default=None, max_length=16384)

    @field_validator("public_key")
    @classmethod
    def validate_public_key(cls, value: str | None) -> str | None:
        value = _strip(value)
        if not value:
            return None
        if any(ord(c) < 32 for c in value) or any(marker in value for marker in JINJA_MARKERS):
            raise ValueError("public_key must be one OpenSSH public key without control characters or templates")
        try:
            load_ssh_public_key(value.encode("utf-8"))
        except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
            raise ValueError("public_key must be a valid OpenSSH public key, not a private key") from exc
        return value

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value):
        value = _strip(value)
        if not value:
            return None
        if not SAFE_TEXT_RE.fullmatch(value) or any(ord(c) < 32 for c in value):
            raise ValueError("full name contains unsupported or shell-sensitive characters")
        return value

    @field_validator("email")
    @classmethod
    def validate_email(cls, value):
        value = value.strip().lower() if value else None
        if value and not EMAIL_RE.fullmatch(value):
            raise ValueError("email address is invalid")
        return value or None

    @field_validator("groups")
    @classmethod
    def validate_groups(cls, value):
        value = _strip(value)
        if not value:
            return None
        value = ",".join(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))
        if not GROUPS_RE.fullmatch(value):
            raise ValueError("groups must be a comma-separated list of safe Linux group names")
        return value

    @field_validator("shell")
    @classmethod
    def validate_shell(cls, value):
        value = _strip(value)
        if not value:
            return None
        if value not in ALLOWED_SHELLS:
            raise ValueError("shell is not in the allowed shell list")
        return value


class UserInfo(AccountFields):
    username: str | None = None

    @field_validator("username")
    @classmethod
    def validate_username(cls, value):
        return _validate_optional_linux_name(value)

    @model_validator(mode="after")
    def resolve_username(self):
        if not self.username:
            if not self.email:
                raise ValueError("provide a username or an email to derive it from")
            self.username = _validate_linux_name(self.email.split("@", 1)[0])
        if not self.full_name:
            raise ValueError("full name is required")
        return self


class UserEdit(AccountFields):
    username: str
    password: str | None = Field(default=None, repr=False)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str | None) -> str | None:
        return _validate_account_password(value, "password") or None

    @field_validator("username")
    @classmethod
    def validate_username(cls, value):
        return _validate_linux_name(value)

    @model_validator(mode="after")
    def require_change(self):
        if not any((self.full_name, self.email, self.groups, self.shell, self.grant_sudo, self.public_key, self.password)):
            raise ValueError("provide at least one update field; blank fields keep their current value")
        return self


def _validate_unique_accounts(records):
    names = [record.username for record in records]
    if len(set(names)) != len(names):
        raise ValueError("each username must appear only once")


class BulkUserAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")
    users: list[UserInfo] = Field(min_length=1, max_length=500)
    device_ids: list[int] | None = Field(default=None, max_length=200)
    all_devices: bool = False
    password: str | None = None

    @field_validator("device_ids")
    @classmethod
    def validate_device_ids(cls, value):
        return list(dict.fromkeys(value)) if value else value

    @field_validator("password")
    @classmethod
    def validate_password(cls, value):
        return _validate_account_password(value, "password")

    @model_validator(mode="after")
    def validate_targeting(self):
        _validate_device_targeting(self.device_ids, self.all_devices)
        _validate_unique_accounts(self.users)
        return self


class BulkUserUpdate(AccountFields):
    request_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")
    users: list[UserEdit] | None = Field(default=None, min_length=1, max_length=500)
    usernames: list[str] | None = Field(default=None, min_length=1, max_length=500)
    device_ids: list[int] | None = Field(default=None, max_length=200)
    all_devices: bool = False

    @field_validator("usernames")
    @classmethod
    def validate_usernames(cls, value):
        return [_validate_linux_name(item) for item in value] if value else value

    @field_validator("device_ids")
    @classmethod
    def validate_device_ids(cls, value):
        return list(dict.fromkeys(value)) if value else value

    @property
    def updates(self) -> list[UserEdit]:
        return self.users or [UserEdit(username=name, full_name=self.full_name,
                                      email=self.email, groups=self.groups, shell=self.shell, grant_sudo=self.grant_sudo, public_key=self.public_key)
                              for name in self.usernames or []]

    @model_validator(mode="after")
    def validate_targeting(self):
        _validate_device_targeting(self.device_ids, self.all_devices)
        if bool(self.users) == bool(self.usernames):
            raise ValueError("provide either per-user records or usernames with shared changes")
        if self.users and any((self.full_name, self.email, self.groups, self.shell, self.grant_sudo is not None, self.public_key)):
            raise ValueError("shared changes cannot be combined with per-user records")
        _validate_unique_accounts(self.updates)
        return self


class ChangePasswordRequest(BaseModel):
    request_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")
    device_ids: list[int] | None = None
    all_devices: bool = False
    new_password: str
    force_change: bool = False

    @field_validator("device_ids")
    @classmethod
    def validate_device_ids(cls, value: list[int] | None) -> list[int] | None:
        return list(dict.fromkeys(value)) if value else value

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return _validate_account_password(value, "new_password") or ""

    @model_validator(mode="after")
    def validate_targeting(self):
        _validate_device_targeting(self.device_ids, self.all_devices)
        return self


class BulkPasswordResetRequest(BaseModel):
    request_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")
    device_ids: list[int] | None = None
    all_devices: bool = False
    usernames: list[str] | None = None
    temp_password: str | None = None

    @field_validator("device_ids")
    @classmethod
    def validate_device_ids(cls, value: list[int] | None) -> list[int] | None:
        return list(dict.fromkeys(value)) if value else value

    @field_validator("usernames")
    @classmethod
    def validate_usernames(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [_validate_linux_name(item) for item in value]

    @field_validator("temp_password")
    @classmethod
    def validate_temp_password(cls, value: str | None) -> str | None:
        return _validate_account_password(value, "temp_password")

    @model_validator(mode="after")
    def validate_targeting(self):
        _validate_device_targeting(self.device_ids, self.all_devices)
        return self


class SudoersRequest(BaseModel):
    request_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")
    device_ids: list[int] | None = None
    all_devices: bool = False

    @field_validator("device_ids")
    @classmethod
    def validate_device_ids(cls, value: list[int] | None) -> list[int] | None:
        return list(dict.fromkeys(value)) if value else value

    @model_validator(mode="after")
    def validate_targeting(self):
        _validate_device_targeting(self.device_ids, self.all_devices)
        return self


class RemoveUserRequest(BaseModel):
    request_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")
    device_ids: list[int] | None = None
    all_devices: bool = False
    remove_home: bool = False

    @field_validator("device_ids")
    @classmethod
    def validate_device_ids(cls, value: list[int] | None) -> list[int] | None:
        return list(dict.fromkeys(value)) if value else value

    @model_validator(mode="after")
    def validate_targeting(self):
        _validate_device_targeting(self.device_ids, self.all_devices)
        return self


# Jobs
class JobSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    job_id: str
    playbook: str
    target_devices: str | None
    status: str
    started_at: datetime | None
    finished_at: datetime | None
    duration_seconds: int | None
    triggered_by: str | None
    error_summary: str | None
    recap: str | None
    created_at: datetime | None
    result_artifacts: list[dict] = Field(default_factory=list)
    execution_kind: str | None = None
    phase: str | None = None
    device_results: list[dict] = Field(default_factory=list)


class JobResponse(JobSummaryResponse):
    extra_vars: str | None
    output_log: str | None


# Chat
class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=32_768)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=100)
    job_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    device_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_last_message(self):
        if self.messages[-1].role != "user":
            raise ValueError("the last chat message must have the user role")
        return self
