"""The named pipes yasbc and the bar talk over, and how their messages are encoded."""

import json

import pywintypes
import win32event
import win32file
import win32pipe

from core.utils.win32.bindings.kernel32 import ReadFile, WriteFile

CLI_SERVER_PIPE_NAME = r"\\.\pipe\yasb_pipe_cli"
LOG_SERVER_PIPE_NAME = r"\\.\pipe\yasb_pipe_log"
BUFSIZE = 65536


def _complete(handle, overlapped, stop_event):
    while win32event.WaitForSingleObject(overlapped.hEvent, 100) == 258:
        if stop_event.is_set():
            win32file.CancelIo(handle)
            break
    try:
        return win32file.GetOverlappedResult(handle, overlapped, True)
    except pywintypes.error as error:
        if error.winerror == 995 and stop_event.is_set():
            return None
        raise


def connect_pipe(handle, stop_event) -> bool:
    overlapped = pywintypes.OVERLAPPED()
    overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
    try:
        try:
            win32pipe.ConnectNamedPipe(handle, overlapped)
        except pywintypes.error as error:
            if error.winerror == 535:
                return not stop_event.is_set()
            if error.winerror != 997:
                raise
        return _complete(handle, overlapped, stop_event) is not None
    finally:
        overlapped.hEvent.Close()


def read_pipe(handle, stop_event) -> tuple[bool, bytes]:
    overlapped = pywintypes.OVERLAPPED()
    overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
    buffer = win32file.AllocateReadBuffer(BUFSIZE)
    try:
        try:
            win32file.ReadFile(handle, buffer, overlapped)
            count = _complete(handle, overlapped, stop_event)
            return count is not None, bytes(buffer[:count]) if count is not None else b""
        except pywintypes.error as error:
            if error.winerror in (109, 232):
                return False, b""
            raise
    finally:
        overlapped.hEvent.Close()


def write_pipe(handle, data: bytes, stop_event) -> bool:
    overlapped = pywintypes.OVERLAPPED()
    overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
    try:
        win32file.WriteFile(handle, data, overlapped)
        return _complete(handle, overlapped, stop_event) == len(data)
    finally:
        overlapped.hEvent.Close()


def write_message(handle: int, msg_dict: dict[str, str], *, stop_event=None):
    try:
        data = json.dumps(msg_dict).encode("utf-8")
    except Exception as e:
        print(f"JSON encode error: {e}")
        print(f"Data: {msg_dict}")
        return False
    success = WriteFile(handle, data) if stop_event is None else write_pipe(handle, data, stop_event)
    return success


def read_message(handle: int, *, stop_event=None) -> dict[str, str] | None:
    success, data = ReadFile(handle, BUFSIZE) if stop_event is None else read_pipe(handle, stop_event)
    if not success or len(data) == 0:
        return None
    try:
        messages: list[str] = []
        # This is needed in case there are multiple json objects in one data block
        for line in data.split(b"\0"):
            if not line.strip():
                continue
            json_object = json.loads(line.decode().strip())
            if json_object.get("type") == "DATA":
                messages.append(json_object.get("data"))
            else:
                # If it's ping/pong, just return the object as is
                return json_object
        return {"type": "DATA", "data": "\n".join(messages)}
    except json.JSONDecodeError as e:
        print(f"JSON decode error: {e}")
        print(f"Data: {data}")
        return None
