#pragma once
#include <windows.h>

// 宿主与 Explorer 共用的请求及响应布局。
struct Header {
    DWORD magic, command, sequence, bytes;
    HRESULT result;
    LONG done;
    HRESULT failure;
    DWORD reserved;
};
