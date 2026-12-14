#!/usr/bin/env python3
"""Root-owned Wi-Fi helper. Only wlan0 and Wi-Fi profiles can be controlled.

CSBS talks to a group-restricted Unix socket, never to a shell or sudo. Pending
switches survive helper crashes/reboots and restore the previous profile unless
the operator explicitly confirms the new connection in CSBS.
"""
from __future__ import annotations

import configparser
import io
import json
import os
from pathlib import Path
import socketserver
import socket
import subprocess
import threading
import time
import uuid

INTERFACE = "wlan0"
HOTSPOT_UUID = "2b42e7f0-e276-4c93-a714-88961f0a9024"
SOCKET = Path("/run/csbs-network/control.sock")
STATE = Path("/var/lib/csbs-network/state.json")
PROFILE = Path("/etc/NetworkManager/system-connections/csbs-hotspot.nmconnection")
TIMEOUT = 180


def nm(*args):
    result = subprocess.run(["/usr/bin/nmcli", "--colors", "no", "--escape", "no", *args],
                            capture_output=True, text=True, timeout=45, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
    if result.returncode:
        # nmcli output may contain configuration details; don't forward it to HTTP/logs.
        raise RuntimeError("NetworkManager не выполнил команду. Проверьте Wi-Fi через локальную консоль.")
    return result.stdout.rstrip("\n")


def atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def keyfile_string(value):
    return value.replace("\\", "\\\\").replace(" ", "\\s")


def validate_hotspot(ssid, password):
    if (not isinstance(ssid, str) or not 1 <= len(ssid.encode()) <= 32
            or ssid != ssid.strip() or any(ord(c) < 32 or ord(c) == 127 for c in ssid)):
        raise ValueError("Имя сети: 1–32 байта без управляющих символов и пробелов по краям")
    if (not isinstance(password, str) or not 8 <= len(password) <= 63
            or any(ord(c) < 32 or ord(c) > 126 for c in password)):
        raise ValueError("Пароль: 8–63 печатных ASCII-символа")


class Controller:
    def __init__(self, state_path=STATE):
        self.path = state_path
        self.lock = threading.RLock()
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {"pending": None, "message": None}
        self.timer = None

    def save(self):
        atomic_json(self.path, self.state)

    def profiles(self):
        result = []
        for line in nm("-t", "-f", "UUID,TYPE", "connection", "show").splitlines():
            identity, kind = line.split(":", 1)
            if kind != "802-11-wireless":
                continue
            fields = nm("-g", "connection.id,802-11-wireless.mode,802-11-wireless.ssid,connection.interface-name",
                        "connection", "show", "uuid", identity).split("\n")
            name, mode, ssid, interface = (fields + [""] * 4)[:4]
            if interface not in ("", "--", INTERFACE):
                continue
            if identity == HOTSPOT_UUID or mode in ("", "infrastructure"):
                result.append({"uuid": identity, "name": name, "ssid": ssid, "mode": "hotspot" if identity == HOTSPOT_UUID else "client"})
        return result

    def current(self):
        fields = nm("-g", "GENERAL.CON-UUID,IP4.ADDRESS", "device", "show", INTERFACE).splitlines()
        identity = fields[0] if fields and fields[0] != "--" else None
        return identity, [value.split("/")[0] for value in fields[1:] if value and value != "--"]

    def status(self):
        managed = nm("-g", "GENERAL.NM-MANAGED", "device", "show", INTERFACE) == "yes"
        profiles = self.profiles()
        active, addresses = self.current()
        hotspot = next((p for p in profiles if p["uuid"] == HOTSPOT_UUID), None)
        selected = next((p for p in profiles if p["uuid"] == active), None)
        pending = self.state.get("pending")
        return {"available": True, "managed": managed, "reason": None if managed else "wlan0 ещё не переведён под NetworkManager",
                "mode": selected["mode"] if selected else "unknown", "active_uuid": active,
                "ssid": selected["ssid"] if selected else None, "addresses": addresses,
                "client_profiles": [p for p in profiles if p["mode"] == "client"],
                "hotspot": {"configured": bool(hotspot), "ssid": hotspot["ssid"] if hotspot else "CSBS", "url": "http://192.168.50.1:8000"},
                "pending": dict({key: pending[key] for key in ("transaction_id", "target_uuid", "mode", "deadline", "phase")},
                                remaining_seconds=max(0, int(pending["deadline_monotonic"] - time.monotonic()))) if pending else None,
                "message": self.state.get("message"),
                "client_urls": self.state.get("client_urls", []), "hostname_url": f"http://{socket.gethostname()}.local:8000"}

    def configure(self, ssid, password):
        validate_hotspot(ssid, password)
        active, _ = self.current()
        if self.state.get("pending") or active == HOTSPOT_UUID:
            raise RuntimeError("Сначала вернитесь в общую сеть и завершите переключение")
        config = configparser.ConfigParser(interpolation=None)
        config["connection"] = {"id": "csbs-hotspot", "uuid": HOTSPOT_UUID, "type": "wifi", "interface-name": INTERFACE, "autoconnect": "false"}
        config["wifi"] = {"mode": "ap", "band": "bg", "ssid": keyfile_string(ssid)}
        config["wifi-security"] = {"key-mgmt": "wpa-psk", "proto": "rsn;", "psk": keyfile_string(password)}
        config["ipv4"] = {"method": "shared", "address1": "192.168.50.1/24", "never-default": "true"}
        config["ipv6"] = {"method": "disabled"}
        stream = io.StringIO()
        config.write(stream, space_around_delimiters=False)
        temporary = PROFILE.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as output:
            output.write(stream.getvalue())
        previous = PROFILE.read_bytes() if PROFILE.exists() else None
        os.replace(temporary, PROFILE)
        try:
            nm("connection", "load", str(PROFILE))
        except (RuntimeError, subprocess.SubprocessError):
            if previous is None:
                PROFILE.unlink(missing_ok=True)
            else:
                PROFILE.write_bytes(previous)
            raise
        return self.status()

    def activate(self, identity):
        nm("--wait", "30", "connection", "up", "uuid", identity, "ifname", INTERFACE)

    def switch(self, mode, profile_uuid=None):
        if self.state.get("pending"):
            raise RuntimeError("Предыдущее переключение ещё не подтверждено")
        view = self.status()
        if not view["managed"]:
            raise RuntimeError(view["reason"])
        target = HOTSPOT_UUID if mode == "hotspot" else profile_uuid if mode == "client" else None
        allowed = {p["uuid"] for p in self.profiles() if p["mode"] == mode}
        original = view["active_uuid"]
        if not target or target not in allowed or not original:
            raise ValueError("Выберите сохранённую Wi-Fi-сеть; текущее подключение должно быть активно")
        if target == original:
            raise ValueError("Этот режим и сеть уже включены")
        if mode == "hotspot":
            if nm("-g", "WIFI-PROPERTIES.AP", "device", "show", INTERFACE) != "yes":
                raise RuntimeError("Адаптер не поддерживает точку доступа")
            # Don't place the hotspot inside an existing connected IPv4 subnet.
            import ipaddress
            routes = json.loads(subprocess.check_output(["/usr/sbin/ip", "-j", "-4", "route"], text=True))
            network = ipaddress.ip_network("192.168.50.0/24")
            if any(r.get("dst") not in (None, "default") and network.overlaps(ipaddress.ip_network(r["dst"], strict=False)) for r in routes):
                raise RuntimeError("Подсеть 192.168.50.0/24 уже используется. Измените сетевую конфигурацию через консоль.")
        if view["mode"] == "client":
            self.state["client_urls"] = [f"http://{ip}:8000" for ip in view["addresses"]]
        restore = {}
        for identity in {original, target, HOTSPOT_UUID}:
            if identity in {p["uuid"] for p in self.profiles()}:
                fields = nm("-g", "connection.autoconnect,connection.autoconnect-priority", "connection", "show", "uuid", identity).splitlines()
                restore[identity] = fields
        pending = {"transaction_id": str(uuid.uuid4()), "original_uuid": original, "target_uuid": target,
                   "restore": restore,
                   "mode": mode, "deadline": time.time() + TIMEOUT,
                   "deadline_monotonic": time.monotonic() + TIMEOUT, "phase": "scheduled"}
        self.state.update(pending=pending, message=None)
        self.save()  # Arm recovery before any change, including a helper crash.
        self.timer = threading.Timer(5, self.apply, args=(pending["transaction_id"],))
        self.timer.daemon = True
        self.timer.start()
        return self.status()

    def apply(self, transaction):
        with self.lock:
            pending = self.state.get("pending")
            if not pending or pending["transaction_id"] != transaction:
                return
            pending["phase"] = "switching"
            self.save()
            try:
                self.activate(pending["target_uuid"])
                pending["phase"] = "awaiting_confirmation"
                self.save()
            except (RuntimeError, subprocess.SubprocessError):
                self.rollback("Не удалось подключиться. Восстановлена прежняя сеть.")
                return
            self.timer = threading.Timer(max(0, pending["deadline_monotonic"] - time.monotonic()), self.expire, args=(transaction,))
            self.timer.daemon = True
            self.timer.start()

    def rollback(self, message):
        pending = self.state.get("pending")
        if not pending:
            return
        try:
            for identity, fields in pending.get("restore", {}).items():
                nm("connection", "modify", "uuid", identity, "connection.autoconnect", fields[0], "connection.autoconnect-priority", fields[1])
            self.activate(pending["original_uuid"])
        except (RuntimeError, subprocess.SubprocessError):
            pending["phase"] = "rollback_failed"
            self.state["message"] = "Не удалось восстановить сеть. Повтор возврата выполняется автоматически; доступна локальная консоль."
            self.save()
            self.timer = threading.Timer(30, self.expire, args=(pending["transaction_id"],))
            self.timer.daemon = True
            self.timer.start()
            return
        self.state.update(pending=None, message=message)
        self.save()

    def expire(self, transaction):
        with self.lock:
            if self.state.get("pending", {}) and self.state["pending"]["transaction_id"] == transaction:
                self.rollback("Переключение не подтверждено. Восстановлена прежняя сеть.")

    def finish(self, transaction, cancel=False):
        pending = self.state.get("pending")
        if not pending or pending["transaction_id"] != transaction:
            raise RuntimeError("Переключение уже завершено или устарело")
        if cancel:
            # Keep HTTP responsive while the caller's network is about to disappear.
            pending["phase"] = "rolling_back"
            self.save()
            self.timer = threading.Timer(2, self.expire, args=(transaction,))
            self.timer.daemon = True
            self.timer.start()
            return self.status()
        active, addresses = self.current()
        if (pending["deadline_monotonic"] <= time.monotonic() or pending["phase"] != "awaiting_confirmation"
                or active != pending["target_uuid"] or not addresses):
            raise RuntimeError("Новый режим ещё не готов или время подтверждения истекло")
        nm("connection", "modify", "uuid", active, "connection.autoconnect", "yes", "connection.autoconnect-priority", "100")
        if pending["mode"] == "client":
            nm("connection", "modify", "uuid", HOTSPOT_UUID, "connection.autoconnect", "no")
        self.state.update(pending=None, message="Режим Wi-Fi сохранён для следующих включений Raspberry.")
        self.save()
        if self.timer:
            self.timer.cancel()
        return self.status()

    def dispatch(self, data):
        with self.lock:
            action = data.get("action")
            if action == "status":
                return self.status()
            if action == "configure":
                return self.configure(data.get("ssid"), data.get("password"))
            if action == "switch":
                return self.switch(data.get("mode"), data.get("profile_uuid"))
            if action in ("confirm", "cancel"):
                return self.finish(data.get("transaction_id"), action == "cancel")
            raise ValueError("Неизвестная команда Wi-Fi")


def main():
    controller = Controller()
    if controller.state.get("pending"):
        controller.rollback("После перезапуска восстановлена прежняя сеть: переключение не было подтверждено.")

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.request.settimeout(5)
            try:
                line = self.rfile.readline(8193)
                if len(line) > 8192:
                    raise ValueError("Запрос слишком большой")
                data = json.loads(line)
                if not isinstance(data, dict):
                    raise ValueError("Некорректный запрос")
                response = controller.dispatch(data)
            except (ValueError, RuntimeError) as exc:
                response = {"error": str(exc)}
            except Exception:
                response = {"error": "Служба Wi-Fi не выполнила запрос. Проверьте локальную консоль."}
            self.wfile.write(json.dumps(response, ensure_ascii=False).encode() + b"\n")

    SOCKET.unlink(missing_ok=True)
    with socketserver.ThreadingUnixStreamServer(str(SOCKET), Handler) as server:
        os.chmod(SOCKET, 0o660)
        server.serve_forever()


if __name__ == "__main__":
    main()
