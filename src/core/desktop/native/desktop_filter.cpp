#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <objbase.h>
#include <commctrl.h>
#include <shlobj.h>
#include <exdisp.h>
#include <servprov.h>
#include <shlguid.h>
#include <wincrypt.h>
#include <winrt/Windows.Data.Json.h>
#include <winrt/Windows.Foundation.Collections.h>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>
#include "desktop_filter_protocol.h"

using namespace winrt;
using namespace Windows::Data::Json;

constexpr DWORD Magic = 0x59444631;
constexpr size_t MappingSize = 4 * 1024 * 1024;
constexpr UINT_PTR SubclassId = 0x59444631;

struct NoCase {
    bool operator()(const std::wstring& left, const std::wstring& right) const {
        return CompareStringOrdinal(left.c_str(), -1, right.c_str(), -1, TRUE) == CSTR_LESS_THAN;
    }
};

struct Item {
    std::wstring name, display;
    std::vector<BYTE> pidl;
    POINT position{};
    SFGAOF attributes{};
    PCUITEMID_CHILD id() const { return reinterpret_cast<PCUITEMID_CHILD>(pidl.data()); }
};

struct Watch {
    handle owner, cleaned;
    HMODULE module{};
    HWND window{};
    DWORD ownerId{};
    ~Watch() { if (module) FreeLibrary(module); }
};

static UINT ControlMessage() { return RegisterWindowMessageW(L"YASB.DesktopFilter.Control.v1"); }
static LRESULT CALLBACK ViewProc(HWND, UINT, WPARAM, LPARAM, UINT_PTR, DWORD_PTR);
static DWORD WINAPI WatchOwner(void*);
static void Require(bool value) { if (!value) throw_hresult(E_UNEXPECTED); }

static void RemoveBackgroundMenu(DWORD owner) {
    for (const auto* verb : {L"YASBYike.NewBox", L"YASBYike.Arrange"}) {
        const std::wstring path = std::wstring(L"Software\\Classes\\DesktopBackground\\Shell\\") + verb;
        HKEY key = nullptr;
        const LSTATUS opened = RegOpenKeyExW(HKEY_CURRENT_USER, path.c_str(), 0, KEY_QUERY_VALUE, &key);
        if (opened == ERROR_FILE_NOT_FOUND) continue;
        check_hresult(HRESULT_FROM_WIN32(opened));
        DWORD registeredOwner = 0, bytes = sizeof(registeredOwner);
        const LSTATUS queried = RegGetValueW(key, nullptr, L"YASBOwner", RRF_RT_REG_DWORD, nullptr,
                                             &registeredOwner, &bytes);
        RegCloseKey(key);
        check_hresult(HRESULT_FROM_WIN32(queried));
        if (registeredOwner == owner) check_hresult(HRESULT_FROM_WIN32(RegDeleteTreeW(HKEY_CURRENT_USER, path.c_str())));
    }
    SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, nullptr, nullptr);
}

class DesktopFilter {
public:
    HWND window{}, listing{};
    DWORD owner{};
    handle mapping;
    std::unique_ptr<void, decltype(&UnmapViewOfFile)> mapped{nullptr, UnmapViewOfFile};
    Header* header{};
    Watch* watch{};
    com_ptr<IShellView> view;
    com_ptr<IFolderView2> files;
    com_ptr<IShellFolderView> legacy;
    com_ptr<IShellFolder> folder;
    std::set<std::wstring, NoCase> excluded;
    std::map<std::wstring, Item, NoCase> hidden;
    bool syncing = false;
    bool viewAttached = false, listAttached = false;

    DesktopFilter(HWND target, DWORD process, HANDLE map, Header* shared)
        : window(target), owner(process), mapping(map), mapped(shared, UnmapViewOfFile), header(shared) {
        com_ptr<IShellWindows> windows;
        check_hresult(CoCreateInstance(CLSID_ShellWindows, nullptr, CLSCTX_LOCAL_SERVER, IID_PPV_ARGS(windows.put())));
        VARIANT location{};
        location.vt = VT_I4;
        com_ptr<IDispatch> dispatch;
        long nativeWindow = 0;
        const HRESULT found = windows->FindWindowSW(&location, &location, SWC_DESKTOP, &nativeWindow,
                                                    SWFO_NEEDDISPATCH, dispatch.put());
        check_hresult(found);
        // Explorer 刚启动时可返回 S_FALSE 和空对象，等待桌面就绪后重新连接。
        if (found != S_OK || !dispatch) throw_hresult(HRESULT_FROM_WIN32(ERROR_NOT_READY));
        auto provider = dispatch.as<IServiceProvider>();
        if (!provider) throw_hresult(HRESULT_FROM_WIN32(ERROR_NOT_READY));
        com_ptr<IShellBrowser> browser;
        check_hresult(provider->QueryService(SID_STopLevelBrowser, IID_PPV_ARGS(browser.put())));
        if (!browser) throw_hresult(HRESULT_FROM_WIN32(ERROR_NOT_READY));
        check_hresult(browser->QueryActiveShellView(view.put()));
        if (!view) throw_hresult(HRESULT_FROM_WIN32(ERROR_NOT_READY));
        HWND actual = nullptr;
        check_hresult(view->GetWindow(&actual));
        Require(actual == target);
        files = view.as<IFolderView2>();
        legacy = view.as<IShellFolderView>();
        check_hresult(files->GetFolder(IID_PPV_ARGS(folder.put())));
        listing = FindWindowExW(window, nullptr, L"SysListView32", nullptr);
        check_bool(listing != nullptr);
    }

    Item ReadItem(PCUITEMID_CHILD pidl, POINT position) {
        Item result;
        com_ptr<IShellItem> item;
        check_hresult(SHCreateItemWithParent(nullptr, folder.get(), pidl, IID_PPV_ARGS(item.put())));
        PWSTR name = nullptr;
        check_hresult(item->GetDisplayName(SIGDN_DESKTOPABSOLUTEPARSING, &name));
        std::unique_ptr<wchar_t, decltype(&CoTaskMemFree)> ownedName(name, CoTaskMemFree);
        result.name = name;
        PWSTR display = nullptr;
        check_hresult(item->GetDisplayName(SIGDN_NORMALDISPLAY, &display));
        std::unique_ptr<wchar_t, decltype(&CoTaskMemFree)> ownedDisplay(display, CoTaskMemFree);
        result.display = display;
        check_hresult(item->GetAttributes(SFGAO_FILESYSTEM | SFGAO_FOLDER | SFGAO_LINK, &result.attributes));
        const UINT size = ILGetSize(pidl);
        Require(size > 2);
        const auto data = reinterpret_cast<const BYTE*>(pidl);
        result.pidl.assign(data, data + size);
        result.position = position;
        return result;
    }

    std::map<std::wstring, Item, NoCase> Visible() {
        int count = 0;
        check_hresult(files->ItemCount(SVGIO_ALLVIEW, &count));
        std::map<std::wstring, Item, NoCase> result;
        for (int index = 0; index < count; ++index) {
            PITEMID_CHILD pidl = nullptr;
            check_hresult(files->Item(index, &pidl));
            std::unique_ptr<void, decltype(&CoTaskMemFree)> owned(
                reinterpret_cast<void*>(reinterpret_cast<UINT_PTR>(pidl)), CoTaskMemFree);
            POINT position{};
            check_hresult(files->GetItemPosition(pidl, &position));
            check_bool(ClientToScreen(listing, &position));
            auto item = ReadItem(pidl, position);
            result.emplace(item.name, std::move(item));
        }
        return result;
    }

    bool Exists(const Item& item) {
        if (!(item.attributes & SFGAO_FILESYSTEM)) return true;
        if (GetFileAttributesW(item.name.c_str()) != INVALID_FILE_ATTRIBUTES) return true;
        const DWORD error = GetLastError();
        if (error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND) return false;
        throw_hresult(HRESULT_FROM_WIN32(error));
    }

    void Sync() {
        if (syncing) return;
        syncing = true;
        struct Guard { bool& value; ~Guard() { value = false; } } reset{syncing};
        auto visible = Visible();
        for (auto entry = hidden.begin(); entry != hidden.end();) {
            if (!excluded.contains(entry->first)) {
                auto& item = entry->second;
                if (Exists(item)) {
                    if (!visible.contains(entry->first)) {
                        UINT index = UINT_MAX;
                        check_hresult(legacy->AddObject(const_cast<PUITEMID_CHILD>(item.id()), &index));
                        Require(index != UINT_MAX);
                    }
                    POINT position = item.position;
                    if (MonitorFromPoint(position, MONITOR_DEFAULTTONULL)) {
                        check_bool(ScreenToClient(listing, &position));
                        PCUITEMID_CHILD pidl = item.id();
                        check_hresult(files->SelectAndPositionItems(1, &pidl, &position, SVSI_POSITIONITEM));
                    }
                }
                entry = hidden.erase(entry);
            } else {
                ++entry;
            }
        }
        for (const auto& entry : visible) {
            if (!excluded.contains(entry.first)) continue;
            hidden.try_emplace(entry.first, entry.second);
            UINT index = UINT_MAX;
            check_hresult(legacy->RemoveObject(const_cast<PUITEMID_CHILD>(entry.second.id()), &index));
            Require(index != UINT_MAX);
        }
    }

    JsonArray Snapshot() {
        Sync();
        auto all = Visible();
        for (auto entry = hidden.begin(); entry != hidden.end();) {
            if (!Exists(entry->second)) {
                entry = hidden.erase(entry);
            } else {
                auto item = ReadItem(entry->second.id(), entry->second.position);
                all.insert_or_assign(entry->first, std::move(item));
                ++entry;
            }
        }
        JsonArray result;
        for (const auto& entry : all) {
            const auto& item = entry.second;
            DWORD count = 0;
            check_bool(CryptBinaryToStringW(item.pidl.data(), static_cast<DWORD>(item.pidl.size()),
                                            CRYPT_STRING_BASE64 | CRYPT_STRING_NOCRLF, nullptr, &count));
            std::wstring encoded(count, L'\0');
            check_bool(CryptBinaryToStringW(item.pidl.data(), static_cast<DWORD>(item.pidl.size()),
                                            CRYPT_STRING_BASE64 | CRYPT_STRING_NOCRLF, encoded.data(), &count));
            encoded.resize(count);
            while (!encoded.empty() && encoded.back() == L'\0') encoded.pop_back();
            JsonObject value;
            value.Insert(L"name", JsonValue::CreateStringValue(item.display));
            value.Insert(L"parsing_name", JsonValue::CreateStringValue(item.name));
            value.Insert(L"attributes", JsonValue::CreateNumberValue(item.attributes));
            value.Insert(L"pidl", JsonValue::CreateStringValue(encoded));
            result.Append(value);
        }
        return result;
    }

    void Update(const JsonArray& names) {
        std::set<std::wstring, NoCase> next;
        for (const auto& value : names) next.emplace(value.GetString());
        excluded.swap(next);
        Sync();
        RedrawWindow(listing, nullptr, nullptr, RDW_INVALIDATE | RDW_ERASE);
    }

    void Attach() {
        check_bool(SetWindowSubclass(window, ViewProc, SubclassId, 0));
        viewAttached = true;
        if (!SetWindowSubclass(listing, ViewProc, SubclassId, 0)) {
            const DWORD error = GetLastError();
            RemoveWindowSubclass(window, ViewProc, SubclassId);
            viewAttached = false;
            throw_hresult(HRESULT_FROM_WIN32(error ? error : ERROR_INVALID_FUNCTION));
        }
        listAttached = true;
    }

    void RemoveCallbacks() {
        if (listAttached) { RemoveWindowSubclass(listing, ViewProc, SubclassId); listAttached = false; }
        if (viewAttached) { RemoveWindowSubclass(window, ViewProc, SubclassId); viewAttached = false; }
    }

    JsonArray InstallBackgroundMenu(const JsonArray& commands) {
        Require(commands.Size() == 2);
        const wchar_t* verbs[] = {L"YASBYike.NewBox", L"YASBYike.Arrange"};
        const wchar_t* labels[] = {L"新建盒子", L"整理桌面"};
        for (UINT index = 0; index < 2; ++index) {
            struct Key { HKEY value{}; ~Key() { if (value) RegCloseKey(value); } } key, command;
            const std::wstring path = std::wstring(L"Software\\Classes\\DesktopBackground\\Shell\\") + verbs[index];
            check_hresult(HRESULT_FROM_WIN32(RegCreateKeyExW(HKEY_CURRENT_USER, path.c_str(), 0, nullptr,
                0, KEY_WRITE, nullptr, &key.value, nullptr)));
            const auto setText = [](HKEY target, const wchar_t* name, const std::wstring& value) {
                check_hresult(HRESULT_FROM_WIN32(RegSetValueExW(target, name, 0, REG_SZ,
                    reinterpret_cast<const BYTE*>(value.c_str()), static_cast<DWORD>((value.size() + 1) * sizeof(wchar_t)))));
            };
            setText(key.value, nullptr, labels[index]);
            setText(key.value, L"Position", L"Bottom");
            check_hresult(HRESULT_FROM_WIN32(RegSetValueExW(key.value, L"YASBOwner", 0, REG_DWORD,
                reinterpret_cast<const BYTE*>(&owner), sizeof(owner))));
            check_hresult(HRESULT_FROM_WIN32(RegCreateKeyExW(key.value, L"command", 0, nullptr,
                0, KEY_WRITE, nullptr, &command.value, nullptr)));
            setText(command.value, nullptr, commands.GetAt(index).GetString().c_str());
        }
        SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, nullptr, nullptr);
        JsonArray registered;
        for (const auto* verb : verbs) {
            const std::wstring path = std::wstring(L"Software\\Classes\\DesktopBackground\\Shell\\") + verb;
            DWORD registeredOwner = 0, bytes = sizeof(registeredOwner);
            check_hresult(HRESULT_FROM_WIN32(RegGetValueW(HKEY_CURRENT_USER, path.c_str(), L"YASBOwner",
                RRF_RT_REG_DWORD, nullptr, &registeredOwner, &bytes)));
            Require(registeredOwner == owner);
            JsonObject entry;
            entry.Insert(L"owner", JsonValue::CreateNumberValue(registeredOwner));
            entry.Insert(L"path", JsonValue::CreateStringValue(path));
            registered.Append(entry);
        }
        return registered;
    }

    void Restore() {
        RemoveBackgroundMenu(owner);
        excluded.clear();
        Sync();
        RemoveCallbacks();
        RedrawWindow(listing, nullptr, nullptr, RDW_INVALIDATE | RDW_ERASE);
    }
};

static std::unique_ptr<DesktopFilter> controller;

static void Reply(Header* header, HRESULT result, const hstring& text = {}) {
    const size_t bytes = text.size() * sizeof(wchar_t);
    if (bytes > MappingSize - sizeof(Header)) {
        result = HRESULT_FROM_WIN32(ERROR_INSUFFICIENT_BUFFER);
        header->bytes = 0;
    } else {
        memcpy(header + 1, text.c_str(), bytes);
        header->bytes = static_cast<DWORD>(bytes);
    }
    header->result = result;
    InterlockedExchange(&header->done, 1);
}

static void Detach() {
    if (!controller) return;
    auto* watch = controller->watch;
    controller->Restore();
    controller.reset();
    SetEvent(watch->cleaned.get());
}

static DWORD WINAPI WatchOwner(void* parameter) {
    std::unique_ptr<Watch> watch(static_cast<Watch*>(parameter));
    HANDLE handles[] = {watch->owner.get(), watch->cleaned.get()};
    const DWORD result = WaitForMultipleObjects(2, handles, FALSE, INFINITE);
    if (result == WAIT_OBJECT_0 && WaitForSingleObject(watch->cleaned.get(), 0) != WAIT_OBJECT_0) {
        PostMessageW(watch->window, ControlMessage(), watch->ownerId, 5);
        WaitForSingleObject(watch->cleaned.get(), INFINITE);
    }
    DWORD_PTR response = 0;
    const bool unwound = SendMessageTimeoutW(watch->window, WM_NULL, 0, 0, SMTO_ABORTIFHUNG, 5000, &response) != 0;
    const HMODULE module = watch->module;
    watch->module = nullptr;
    watch.reset();
    if (unwound) FreeLibraryAndExitThread(module, 0);
    return 0;
}

static void Command(HWND window, DWORD owner, DWORD command, DWORD sequence) {
    wchar_t name[100];
    wsprintfW(name, L"Local\\YASB.DesktopFilter.%lu", owner);
    HANDLE mapping = OpenFileMappingW(FILE_MAP_ALL_ACCESS, FALSE, name);
    if (!mapping) return;
    auto* header = static_cast<Header*>(MapViewOfFile(mapping, FILE_MAP_ALL_ACCESS, 0, 0, MappingSize));
    if (!header) { CloseHandle(mapping); return; }
    if (header->sequence != sequence || header->command != command) {
        UnmapViewOfFile(header);
        CloseHandle(mapping);
        return;
    }
    bool starting = false;
    try {
        Require(header->magic == Magic && header->command == command && header->bytes <= MappingSize - sizeof(Header)
                && header->bytes % sizeof(wchar_t) == 0);
        const hstring input(reinterpret_cast<const wchar_t*>(header + 1), header->bytes / sizeof(wchar_t));
        if (command == 1) {
            Require(!controller);
            starting = true;
            HANDLE kept = OpenFileMappingW(FILE_MAP_ALL_ACCESS, FALSE, name);
            check_bool(kept != nullptr);
            auto* shared = static_cast<Header*>(MapViewOfFile(kept, FILE_MAP_ALL_ACCESS, 0, 0, MappingSize));
            check_bool(shared != nullptr);
            controller = std::make_unique<DesktopFilter>(window, owner, kept, shared);
            controller->Attach();
            std::unique_ptr<Watch> watch = std::make_unique<Watch>();
            watch->owner.attach(OpenProcess(SYNCHRONIZE, FALSE, owner));
            check_bool(static_cast<bool>(watch->owner));
            watch->cleaned.attach(CreateEventW(nullptr, TRUE, FALSE, nullptr));
            check_bool(static_cast<bool>(watch->cleaned));
            check_bool(GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS,
                                          reinterpret_cast<LPCWSTR>(&WatchOwner), &watch->module));
            watch->window = window;
            watch->ownerId = owner;
            controller->watch = watch.get();
            HANDLE thread = CreateThread(nullptr, 0, WatchOwner, watch.get(), 0, nullptr);
            check_bool(thread != nullptr);
            watch.release();
            CloseHandle(thread);
            Reply(header, S_OK);
        } else {
            Require(controller && controller->owner == owner);
            if (command == 2) {
                controller->Update(JsonArray::Parse(input));
                Reply(header, S_OK);
            } else if (command == 3) {
                Reply(header, S_OK, controller->Snapshot().Stringify());
            } else if (command == 4) {
                Detach();
                Reply(header, S_OK);
            } else if (command == 6) {
                Reply(header, S_OK, controller->InstallBackgroundMenu(JsonArray::Parse(input)).Stringify());
            } else {
                throw_hresult(E_INVALIDARG);
            }
        }
    } catch (...) {
        const HRESULT error = to_hresult();
        if (starting && controller) {
            controller->RemoveCallbacks();
            controller.reset();
        }
        Reply(header, error);
    }
    UnmapViewOfFile(header);
    CloseHandle(mapping);
}

static LRESULT CALLBACK ViewProc(HWND window, UINT message, WPARAM wparam, LPARAM lparam, UINT_PTR, DWORD_PTR) {
    if (message == ControlMessage()) {
        if (lparam == 5) {
            if (controller && controller->owner == static_cast<DWORD>(wparam)) {
                try { Detach(); } catch (...) { if (controller) InterlockedExchange(&controller->header->failure, to_hresult()); }
            }
        } else {
            Command(window, static_cast<DWORD>(wparam), static_cast<DWORD>(lparam & 255), static_cast<DWORD>(lparam >> 8));
        }
        return 0;
    }
    // 更新项目显示后，原生窗口继续处理绘制、鼠标、菜单及键盘消息。
    if (controller && (message == WM_PAINT || message == WM_ERASEBKGND || message == WM_PRINTCLIENT
        || message == WM_KEYDOWN || message == WM_SYSKEYDOWN || message == WM_LBUTTONDOWN
        || message == WM_RBUTTONDOWN || message == WM_CONTEXTMENU)) {
        try { controller->Sync(); }
        catch (...) { InterlockedExchange(&controller->header->failure, to_hresult()); }
    }
    return DefSubclassProc(window, message, wparam, lparam);
}

extern "C" __declspec(dllexport) LRESULT CALLBACK DesktopFilterProc(int code, WPARAM parameter, LPARAM data) {
    if (code >= 0 && parameter == PM_REMOVE) {
        const auto message = reinterpret_cast<MSG*>(data);
        if (message->message == ControlMessage() && (message->lParam & 255) == 1) {
            Command(message->hwnd, static_cast<DWORD>(message->wParam), 1, static_cast<DWORD>(message->lParam >> 8));
            message->message = WM_NULL;
            message->wParam = 0;
            message->lParam = 0;
        }
    }
    return CallNextHookEx(nullptr, code, parameter, data);
}

extern "C" __declspec(dllexport) HRESULT DesktopFilterRemoveMenu(DWORD owner) noexcept {
    try {
        RemoveBackgroundMenu(owner);
        return S_OK;
    } catch (...) {
        return to_hresult();
    }
}
