#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <iostream>
#include <string>
#include <vector>

// 使用 Windows SDK 保存当前真实显示路径，检查进程退出时恢复原来的全部路径与模式。
int main() {
    UINT32 pathCount = 0, modeCount = 0;
    LONG result = GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, &pathCount, &modeCount);
    if (result != ERROR_SUCCESS) return static_cast<int>(result);
    std::vector<DISPLAYCONFIG_PATH_INFO> paths(pathCount);
    std::vector<DISPLAYCONFIG_MODE_INFO> modes(modeCount);
    result = QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, &pathCount, paths.data(), &modeCount, modes.data(), nullptr);
    if (result != ERROR_SUCCESS) return static_cast<int>(result);
    if (pathCount < 2) return ERROR_NOT_SUPPORTED;
    struct Restore {
        UINT32 pathCount, modeCount;
        DISPLAYCONFIG_PATH_INFO* paths;
        DISPLAYCONFIG_MODE_INFO* modes;
        bool changed = false;
        LONG apply() {
            const LONG status = SetDisplayConfig(pathCount, paths, modeCount, modes,
                SDC_APPLY | SDC_USE_SUPPLIED_DISPLAY_CONFIG | SDC_ALLOW_CHANGES);
            if (status == ERROR_SUCCESS) changed = false;
            return status;
        }
        ~Restore() { if (changed) apply(); }
    } restore{pathCount, modeCount, paths.data(), modes.data()};
    std::cout << "ready" << std::endl;
    std::string command;
    while (std::getline(std::cin, command)) {
        if (command == "single") {
            restore.changed = true;
            result = SetDisplayConfig(0, nullptr, 0, nullptr, SDC_APPLY | SDC_TOPOLOGY_INTERNAL);
        } else if (command == "restore") {
            result = restore.apply();
        } else {
            return ERROR_INVALID_PARAMETER;
        }
        std::cout << result << std::endl;
        if (result != ERROR_SUCCESS) return static_cast<int>(result);
    }
    return ERROR_SUCCESS;
}
