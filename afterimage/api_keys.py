"""Windows per-user DPAPI. Bind a pasted API key to one exact service root."""
import base64
import ctypes as ct
import os
import sys
from ctypes import wintypes as wt


class _Blob(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("data", ct.c_void_p)]


def _transform(data, root, *, protect):
    if sys.platform != "win32":
        raise ValueError("直接填写密钥仅适用于 Windows，其他平台请使用环境变量。")
    prefix = ("Afterimage API v1\n" + root.rstrip("/")).encode()
    src = _Blob(len(data), ct.cast(ct.c_char_p(data), ct.c_void_p))
    entropy = _Blob(len(prefix), ct.cast(ct.c_char_p(prefix), ct.c_void_p))
    out = _Blob()
    dll = ct.WinDLL("crypt32")
    func = dll.CryptProtectData if protect else dll.CryptUnprotectData
    func.argtypes = [ct.POINTER(_Blob), ct.c_void_p, ct.POINTER(_Blob), ct.c_void_p,
                     ct.c_void_p, wt.DWORD, ct.POINTER(_Blob)]
    func.restype = wt.BOOL
    free = ct.WinDLL("kernel32").LocalFree
    free.argtypes = [ct.c_void_p]
    free.restype = ct.c_void_p
    if not func(ct.byref(src), None, ct.byref(entropy), None, None, 1, ct.byref(out)):
        raise ValueError("无法使用此密钥，请在当前 Windows 账户下为此地址重新填写。")
    if not out.data:
        raise ValueError("无法使用空密钥")
    try:
        return ct.string_at(out.data, out.size)
    finally:
        ct.memset(out.data, 0, out.size)
        free(out.data)


def _checked(key):
    if not key or not key.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise ValueError("请填写有效的 API Key，不要包含空格或换行。")
    return key


def from_env(name):
    key = os.environ.get(name)
    if not key:
        raise ValueError("服务要求的环境变量未设置")
    return _checked(key)


def seal(key, root):
    return base64.b64encode(_transform(_checked(key).encode(), root, protect=True)).decode("ascii")


def read(spec):
    try:
        data = base64.b64decode(spec["key_dpapi"], validate=True)
        return _checked(_transform(data, spec["base_url"], protect=False).decode("ascii"))
    except (TypeError, ValueError):
        raise ValueError("密钥不可用。请在当前 Windows 账户下为此地址重新填写。") from None
