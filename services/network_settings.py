"""Unprivileged client for the optional, narrowly scoped Raspberry Wi-Fi helper."""
from __future__ import annotations

import json
import socket

SOCKET_PATH = "/run/csbs-network/control.sock"


def network_request(action: str, **parameters) -> dict:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(60)
            client.connect(SOCKET_PATH)
            client.sendall(json.dumps({"action": action, **parameters}).encode() + b"\n")
            with client.makefile("rb") as stream:
                raw = stream.readline(65537)
            if len(raw) > 65536:
                raise OSError("Response too large")
            response = json.loads(raw)
    except (OSError, ValueError):
        if action == "status":
            return {"available": False, "reason": "Управление Wi-Fi не установлено. Требуется Raspberry с NetworkManager."}
        raise RuntimeError("Служба управления Wi-Fi недоступна") from None
    if "error" in response:
        raise RuntimeError(response["error"])
    return response
