"""Windows file-open dialog with an explicit virtual This PC starting folder."""
import ctypes
import os
import uuid
from ctypes import wintypes
from tkinter import filedialog

THIS_PC = '::{20D04FE0-3AEA-1069-A2D8-08002B30309D}'


class GUID(ctypes.Structure):
    _fields_ = [('data', ctypes.c_byte * 16)]

    def __init__(self, value):
        super().__init__()
        ctypes.memmove(ctypes.byref(self), uuid.UUID(value).bytes_le, 16)


def _method(pointer, index, result, *args):
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *args)(table[index])


def _check(hr):
    if hr < 0:
        raise OSError(f'Windows 파일 선택 오류: 0x{hr & 0xffffffff:08X}')


def _release(pointer):
    if pointer.value:
        _method(pointer, 2, wintypes.ULONG)(pointer)


def ask_open_file(*, parent=None, title='파일 선택', filetypes=()):
    if os.name != 'nt':
        return filedialog.askopenfilename(parent=parent, title=title, filetypes=filetypes)
    ole = ctypes.WinDLL('ole32')
    shell = ctypes.WinDLL('shell32')
    initialized = ole.CoInitializeEx(None, 2)
    # Tk may already have initialized the apartment in a different mode.
    if initialized < 0 and (initialized & 0xffffffff) != 0x80010106:
        _check(initialized)
    dialog, folder, selected = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    name = ctypes.c_void_p()
    try:
        clsid = GUID('DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7')
        iid = GUID('D57C7288-D4AD-4768-BE02-9D969532D960')
        _check(ole.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(dialog)))
        item_iid = GUID('43826D1E-E718-42EE-BC55-A1E261C37BFE')
        shell.SHCreateItemFromParsingName.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        _check(shell.SHCreateItemFromParsingName(THIS_PC, None, ctypes.byref(item_iid), ctypes.byref(folder)))
        # SetFolder overrides Windows' previously visited folder on every call.
        _check(_method(dialog, 12, ctypes.c_long, ctypes.c_void_p)(dialog, folder))
        _check(_method(dialog, 17, ctypes.c_long, wintypes.LPCWSTR)(dialog, title))
        options = wintypes.DWORD()
        _check(_method(dialog, 10, ctypes.c_long, ctypes.POINTER(wintypes.DWORD))(dialog, ctypes.byref(options)))
        _check(_method(dialog, 9, ctypes.c_long, wintypes.DWORD)(dialog, options.value | 0x40 | 0x800 | 0x1000 | 0x8))
        if filetypes:
            class Filter(ctypes.Structure):
                _fields_ = [('name', wintypes.LPCWSTR), ('pattern', wintypes.LPCWSTR)]
            filters = (Filter * len(filetypes))(*(Filter(label, ';'.join(pattern.split())) for label, pattern in filetypes))
            _check(_method(dialog, 4, ctypes.c_long, wintypes.UINT, ctypes.POINTER(Filter))(dialog, len(filters), filters))
        owner = parent.winfo_id() if parent is not None else 0
        if owner:
            user = ctypes.WinDLL('user32')
            user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            user.GetAncestor.restype = wintypes.HWND
            owner = user.GetAncestor(owner, 2) or owner
        hr = _method(dialog, 3, ctypes.c_long, wintypes.HWND)(dialog, owner)
        if (hr & 0xffffffff) == 0x800704c7:
            return ''
        _check(hr)
        _check(_method(dialog, 20, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(dialog, ctypes.byref(selected)))
        _check(_method(selected, 5, ctypes.c_long, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(selected, 0x80058000, ctypes.byref(name)))
        return ctypes.wstring_at(name)
    finally:
        if name.value:
            ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            ole.CoTaskMemFree(name)
        for pointer in (selected, folder, dialog):
            _release(pointer)
        if initialized >= 0:
            ole.CoUninitialize()
