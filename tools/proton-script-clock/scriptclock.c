/* version.dll proxy for Dirt Town under Proton.
 *
 * The game meters mod scripts with GetThreadTimes, read at every Luau loop
 * iteration and function call. Windows answers in well under a microsecond.
 * Wine opens and parses /proc/<pid>/task/<tid>/stat: about 6.5 us a call, in
 * 10 ms steps. The metering itself then eats the script's 150 ms a second and
 * the game stops the script ("its steps took more than 150 ms in a second").
 *
 * This points the exe's GetThreadTimes import at the performance counter for
 * the calling thread. The game only uses differences, so its limits still
 * apply, measured in wall time. Nothing on disk is changed.
 */
#include <windows.h>

static BOOL (WINAPI *real_times)(HANDLE, LPFILETIME, LPFILETIME, LPFILETIME, LPFILETIME);
static LONGLONG freq;

static BOOL WINAPI fast_times(HANDLE thread, LPFILETIME created, LPFILETIME exited,
                              LPFILETIME kernel, LPFILETIME user)
{
    LARGE_INTEGER now;
    ULARGE_INTEGER t;
    if (thread != GetCurrentThread())
        return real_times(thread, created, exited, kernel, user);
    QueryPerformanceCounter(&now);
    t.QuadPart = now.QuadPart / freq * 10000000 + now.QuadPart % freq * 10000000 / freq;
    created->dwLowDateTime = created->dwHighDateTime = 0;
    exited->dwLowDateTime = exited->dwHighDateTime = 0;
    kernel->dwLowDateTime = kernel->dwHighDateTime = 0;
    user->dwLowDateTime = t.LowPart;
    user->dwHighDateTime = t.HighPart;
    return TRUE;
}

static void patch_exe(void)
{
    BYTE *base = (BYTE *)GetModuleHandleW(NULL);
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    DWORD rva = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT].VirtualAddress;
    IMAGE_IMPORT_DESCRIPTOR *d;
    if (!rva) return;
    for (d = (IMAGE_IMPORT_DESCRIPTOR *)(base + rva); d->Name; d++) {
        IMAGE_THUNK_DATA *name, *slot;
        if (!d->OriginalFirstThunk) continue;
        name = (IMAGE_THUNK_DATA *)(base + d->OriginalFirstThunk);
        slot = (IMAGE_THUNK_DATA *)(base + d->FirstThunk);
        for (; name->u1.AddressOfData; name++, slot++) {
            DWORD old;
            if (IMAGE_SNAP_BY_ORDINAL(name->u1.Ordinal)) continue;
            if (lstrcmpA((char *)((IMAGE_IMPORT_BY_NAME *)(base + name->u1.AddressOfData))->Name,
                         "GetThreadTimes")) continue;
            if (!VirtualProtect(slot, sizeof *slot, PAGE_READWRITE, &old)) return;
            slot->u1.Function = (ULONGLONG)(ULONG_PTR)fast_times;
            VirtualProtect(slot, sizeof *slot, old, &old);
        }
    }
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD reason, LPVOID reserved)
{
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        LARGE_INTEGER f;
        HMODULE k = GetModuleHandleA("kernel32.dll");
        DisableThreadLibraryCalls(self);
        /* Wine only: real Windows does not need this. */
        if (!GetProcAddress(GetModuleHandleA("ntdll.dll"), "wine_get_version")) return TRUE;
        real_times = (void *)GetProcAddress(k, "GetThreadTimes");
        QueryPerformanceFrequency(&f);
        freq = f.QuadPart;
        if (real_times && freq) patch_exe();
    }
    return TRUE;
}
