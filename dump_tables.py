"""Kinukuha ang listahan ng entity classes at properties (RecvTable) mula sa game.dll ng tumatakbong ks.exe.

Gamit (CMD na "Run as administrator", bukas ang game): python dump_tables.py
Lalabas ang tables.json sa parehong folder. Nagbabasa lang ito ng memory; walang binabago.
"""
import json
import re
import struct
from pathlib import Path

NAME = re.compile(rb"[\x20-\x7e]{1,128}\x00")


def dump(image, base, read):
    """image = bytes ng game.dll sa memory; read(address, size) para sa labas ng image."""
    def mem(a, n):
        o = a - base
        return image[o:o + n] if 0 <= o <= len(image) - n else read(a, n)

    def dword(a):
        d = mem(a, 4)
        return struct.unpack("<I", d)[0] if len(d) == 4 else 0

    def text(a):
        if a < 0x10000:
            return None
        m = NAME.match(mem(a, 129)) or NAME.match(mem(a, 32))
        return m.group()[:-1].decode() if m else None

    def table_name(a):
        if a < 0x10000 or dword(a + 4) > 4096:
            return None
        n = text(dword(a + 12))
        return n if n and n.startswith("DT_") else None

    # ClientClass: {createFn, createEventFn, networkName, recvTable, next, classID}
    classes, roots = {}, []
    for o in range(0, len(image) - 24, 4):
        name_ptr, table = struct.unpack_from("<II", image, o + 8)
        dt = table_name(table)
        name = text(name_ptr) if dt else None
        if name and name.startswith("C"):
            classes[name] = dt
            roots.append(table)

    # Alamin ang laki ng RecvProp: ang stride na pinakamaraming table ang may maayos na pangalan at uri
    def score(stride):
        good = 0
        for t in roots:
            props, count = dword(t), dword(t + 4)
            if 1 < count and all(text(dword(props + i * stride)) and dword(props + i * stride + 4) < 8
                                 for i in range(count)):
                good += 1
        return good

    stride = max(range(40, 100, 4), key=score)
    tables, todo = {}, list(roots)
    while todo:
        t = todo.pop()
        dt = table_name(t)
        if not dt or dt in tables:
            continue
        props = []
        for i in range(dword(t + 4)):
            p = dword(t) + i * stride
            raw = [dword(p + k) for k in range(0, stride, 4)]
            child = None
            for value in raw[2:]:
                if table_name(value):
                    child = table_name(value)
                    todo.append(value)
                    break
            props.append({"name": text(raw[0]), "type": raw[1], "table": child, "raw": raw})
        tables[dt] = props
    return {"stride": stride, "classes": classes, "tables": tables}


def main():
    import ctypes as C
    from ctypes import wintypes as W
    import trace_client as T  # parehong folder

    listing = T.subprocess.run(["tasklist", "/fi", "imagename eq ks.exe", "/fo", "csv", "/nh"],
                               capture_output=True, text=True).stdout
    match = re.search(r'"ks\.exe","(\d+)"', listing, re.I)
    if not match:
        raise SystemExit("Hindi tumatakbo ang ks.exe. Buksan muna ang game.")
    pid = int(match.group(1))

    class MODULE(C.Structure):
        _fields_ = [("size", W.DWORD), ("mid", W.DWORD), ("pid", W.DWORD), ("g", W.DWORD), ("p", W.DWORD),
                    ("base", C.c_void_p), ("length", W.DWORD), ("handle", W.HMODULE),
                    ("name", W.WCHAR * 256), ("path", W.WCHAR * 260)]

    snap = T.proto("CreateToolhelp32Snapshot", W.HANDLE, W.DWORD, W.DWORD)(0x18, pid)
    first = T.proto("Module32FirstW", W.BOOL, W.HANDLE, C.c_void_p)
    following = T.proto("Module32NextW", W.BOOL, W.HANDLE, C.c_void_p)
    entry = MODULE()
    entry.size = C.sizeof(entry)
    ok = first(snap, C.byref(entry))
    while ok and entry.name.lower() != "game.dll":
        ok = following(snap, C.byref(entry))
    if not ok:
        raise SystemExit("Hindi makita ang game.dll. Run as administrator ba ang CMD?")
    base, length = entry.base, entry.length
    process = T.OpenProcess(0x0410, False, pid)

    def read(address, size):
        buf = C.create_string_buffer(size)
        return buf.raw if T.ReadMem(process, address, buf, size, None) else b""

    image = b"".join(read(base + o, 0x1000) or bytes(0x1000) for o in range(0, length, 0x1000))
    result = dump(image, base, read)
    out = Path(__file__).with_name("tables.json")
    out.write_text(json.dumps(result), encoding="utf-8")
    print(f"{len(result['classes'])} class, {len(result['tables'])} table, stride={result['stride']} -> {out}")


if __name__ == "__main__":
    main()
