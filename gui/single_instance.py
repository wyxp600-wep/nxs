# -*- coding: utf-8 -*-
"""QLocalServer/QLocalSocket 单实例：第二个 nxs --gui 把参数转给主实例。"""

from __future__ import annotations

import getpass
import json
import os

from PyQt6.QtCore import QCoreApplication, QObject, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

_APP = None


def _ensure_app() -> None:
    global _APP
    if QCoreApplication.instance() is None:
        _APP = QCoreApplication([])


def server_name() -> str:
    user = getpass.getuser() or "user"
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in user)
    scope = os.environ.get("NXS_INSTANCE_SCOPE", "")
    return f"nxs-gui-{safe}-{scope}" if scope else f"nxs-gui-{safe}"


def send(payload: dict, timeout_ms: int = 1200,
         name: str | None = None) -> bool:
    """连上主实例即转发；连不上说明没有主实例。"""
    _ensure_app()
    socket = QLocalSocket()
    socket.connectToServer(name or server_name())
    if not socket.waitForConnected(timeout_ms):
        return False
    data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    socket.write(data)
    socket.flush()
    socket.waitForBytesWritten(timeout_ms)
    socket.disconnectFromServer()
    return True


class InstanceServer(QObject):
    message = pyqtSignal(dict)

    def __init__(self, parent=None, name: str | None = None):
        super().__init__(parent)
        self.name = name or server_name()
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._connections: list[QLocalSocket] = []

    def listen(self) -> bool:
        # 先清掉崩溃遗留的句柄；只有 send 失败后才会走到这里。
        QLocalServer.removeServer(self.name)
        if not self.server.listen(self.name):
            return False
        self.server.newConnection.connect(self._accept)
        return True

    def _accept(self) -> None:
        connection = self.server.nextPendingConnection()
        if connection is None:
            return
        self._connections.append(connection)
        buffer = bytearray()

        def read() -> None:
            buffer.extend(bytes(connection.readAll()))
            while b"\n" in buffer:
                line, _, rest = bytes(buffer).partition(b"\n")
                buffer.clear()
                buffer.extend(rest)
                try:
                    payload = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(payload, dict):
                    self.message.emit(payload)

        connection.readyRead.connect(read)
        connection.disconnected.connect(lambda: self._drop(connection))
        # 数据可能在 readyRead 连接前就到了，先主动排空一次。
        read()

    def _drop(self, connection: QLocalSocket) -> None:
        if connection in self._connections:
            self._connections.remove(connection)
        connection.deleteLater()

    def close(self) -> None:
        self.server.close()
        QLocalServer.removeServer(self.name)
