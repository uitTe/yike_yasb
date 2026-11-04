"""同用户会话的消息管道，以系统身份核对 JSON 请求。"""

import ctypes as ct
import json
import os
import time
from dataclasses import asdict

import pywintypes
import win32file
import win32pipe
import win32security

from core.desktop.runtime import identity_of, user_acl
from core.desktop.shell.identity import checked
from core.utils.win32.bindings.kernel32 import kernel32 as k


def _peer(handle, *, server: bool):
    pid = ct.c_ulong()
    function = k.GetNamedPipeServerProcessId if server else k.GetNamedPipeClientProcessId
    checked(function(int(handle), ct.byref(pid)))
    return identity_of(pid.value)


def call(address: str, message: dict, *, expected_server=None, timeout: float = 15) -> dict:
    until = time.monotonic() + timeout
    while True:
        try:
            win32pipe.WaitNamedPipe(address, 500)
            handle = win32file.CreateFile(address, 0xC0000000, 0, None, 3, 0, None)
            break
        except pywintypes.error as error:
            if error.winerror not in (2, 121, 231) or time.monotonic() >= until:
                raise
            time.sleep(0.03)
    try:
        peer, current = _peer(handle, server=True), identity_of(os.getpid())
        if peer.sid != current.sid or peer.session != current.session or expected_server is not None and peer != expected_server:
            raise RuntimeError("监督管道服务端身份不符。")
        win32pipe.SetNamedPipeHandleState(handle, 2, None, None)
        request = {**message, "identity": asdict(current)}
        win32file.WriteFile(handle, json.dumps(request).encode())
        _, payload = win32file.ReadFile(handle, 65536)
        response = json.loads(payload)
        if response.get("error"):
            raise RuntimeError(response["error"])
        return response
    finally:
        handle.Close()


class MessageServer:
    def __init__(self, address: str):
        self.address = address
        self.active = False

    def serve_once(self, handler) -> None:
        descriptor = win32security.SECURITY_DESCRIPTOR()
        descriptor.SetSecurityDescriptorDacl(True, user_acl(), False)
        attributes = pywintypes.SECURITY_ATTRIBUTES()
        attributes.SECURITY_DESCRIPTOR = descriptor
        handle = win32pipe.CreateNamedPipe(self.address, 3, 4 | 2, 1, 65536, 65536, 5000, attributes)
        self.active = True
        connected = False
        try:
            try:
                win32pipe.ConnectNamedPipe(handle, None)
            except pywintypes.error as error:
                if error.winerror != 535:
                    raise
            connected = True
            peer, current = _peer(handle, server=False), identity_of(os.getpid())
            _, payload = win32file.ReadFile(handle, 65536)
            message = json.loads(payload)
            if message.pop("identity", None) != asdict(peer) or peer.sid != current.sid or peer.session != current.session:
                raise RuntimeError("监督管道调用者身份不符。")
            response = handler(message, peer)
            win32file.WriteFile(handle, json.dumps(response).encode())
            win32file.FlushFileBuffers(handle)
        finally:
            if connected:
                win32pipe.DisconnectNamedPipe(handle)
            handle.Close()
            self.active = False
