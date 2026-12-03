"""Read-only policy: which OBDb commands this integration will ever send."""

from __future__ import annotations

import re

from .models import Command

ALLOWED_SERVICES = ("01", "21", "22")
SUPPORTED_PROTOCOLS = (None, "15765-4-11bit", "15765-4-29bit")
_FORBIDDEN_PIDS = {("22", "F190")}


def unsupported_reason(command: Command) -> str | None:
    """Return why the command must not be sent, or None if it is allowed.

    The firmware enforces the same allowlist independently.
    """
    if command.service not in ALLOWED_SERVICES:
        return "service_not_allowed"
    pid_len = 4 if command.service == "22" else 2
    if len(command.pid) != pid_len:
        return "bad_pid"
    if (command.service, command.pid) in _FORBIDDEN_PIDS:
        return "vin_service_refused"
    if command.din is not None or command.dout is not None:
        return "needs_diagnostic_session"
    if command.proto not in SUPPORTED_PROTOCOLS:
        return "protocol_not_supported"
    if command.baud is not None or command.init is not None:
        return "k_line_not_supported"
    if not re.fullmatch(r"[0-9A-F]{3}|[0-9A-F]{4}", command.hdr):
        return "bad_header"
    if command.rax is None and (command.is_29bit or command.eax is not None):
        return "missing_reply_address"
    return None
