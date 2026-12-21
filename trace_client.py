"""Ipinapakita ang mga mensahe ng engine (core.dll) ng tumatakbong ks.exe, kasama ang dahilan ng disconnect.

Gamit (CMD na "Run as administrator", habang bukas na ang game at nasa room):
    python trace_client.py
Pindutin ang Start game, tapos Ctrl+C dito. Nakasave din ang lahat sa trace.txt.

Naglalagay lang ito ng pansamantalang breakpoint sa memory ng sarili mong game; walang binabagong file.
"""
import ctypes as C
import re
import struct
import subprocess
import sys
from ctypes import wintypes as W
from pathlib import Path

k32 = C.WinDLL("kernel32", use_last_error=True)

DBG_CONTINUE, DBG_NOT_HANDLED = 0x00010002, 0x80010001
BREAKPOINTS = (0x80000003, 0x4000001F)
SINGLE_STEPS = (0x80000004, 0x4000001E)
# Mga exception na seryoso (crash); ang iba ay karaniwang normal at hindi ilalabas maliban kung second-chance
SERIOUS = {
    0xC0000005: "ACCESS_VIOLATION", 0xC000001D: "ILLEGAL_INSTRUCTION", 0xC0000094: "INT_DIVIDE_BY_ZERO",
    0xC00000FD: "STACK_OVERFLOW", 0xC0000409: "STACK_BUFFER_OVERRUN", 0xC0000374: "HEAP_CORRUPTION",
    0xC0000096: "PRIV_INSTRUCTION", 0xC000008C: "ARRAY_BOUNDS_EXCEEDED", 0xC0000025: "NONCONTINUABLE",
    0xC0000008: "INVALID_HANDLE", 0xC0000142: "DLL_INIT_FAILED", 0x80000001: "GUARD_PAGE",
}
REGS = (("edi", 156), ("esi", 160), ("ebx", 164), ("edx", 168), ("ecx", 172), ("eax", 176), ("ebp", 180))

# RVA ng import table ng core.dll papuntang tier0 -> (pangalan, posisyon ng format string sa stack)
IMPORTS = {
    0x29B43C: ("DevWarning", None), 0x29B448: ("ConWarning", 1), 0x29B544: ("DevMsg", None),
    0x29B550: ("ConDColorMsg", 2), 0x29B55C: ("DevWarning", 1), 0x29B56C: ("ConColorMsg", 2),
    0x29B584: ("Warning", 1), 0x29B588: ("ConDMsg", 1), 0x29B58C: ("DevMsg", 1),
    0x29B590: ("Stage", 1), 0x29B594: ("Msg", 1), 0x29B59C: ("Error", 1), 0x29B5A0: ("ConMsg", 1),
}
# Mga function sa loob ng core.dll
INTERNAL = {
    0x214F0: ("Disconnection", 2), 0x45590: ("Host_Error", 1), 0x454D0: ("Host_EndGame", 2),
    0xB4300: ("CLIENT DISCONNECT", 0),
}


class EXCEPTION_RECORD(C.Structure):
    _fields_ = [("Code", W.DWORD), ("Flags", W.DWORD), ("Record", C.c_void_p), ("Address", C.c_void_p),
                ("NumberParameters", W.DWORD), ("Information", C.c_size_t * 15)]


class EXCEPTION_INFO(C.Structure):
    _fields_ = [("Record", EXCEPTION_RECORD), ("FirstChance", W.DWORD)]


class LOAD_DLL_INFO(C.Structure):
    _fields_ = [("hFile", W.HANDLE), ("Base", C.c_void_p), ("Offset", W.DWORD), ("Size", W.DWORD),
                ("ImageName", C.c_void_p), ("Unicode", W.WORD)]


class EVENT_UNION(C.Union):
    _fields_ = [("Exception", EXCEPTION_INFO), ("LoadDll", LOAD_DLL_INFO), ("raw", C.c_byte * 176)]


class DEBUG_EVENT(C.Structure):
    _fields_ = [("Code", W.DWORD), ("Pid", W.DWORD), ("Tid", W.DWORD), ("u", EVENT_UNION)]


class CONTEXT32(C.Structure):
    _fields_ = [("ContextFlags", W.DWORD), ("_a", C.c_byte * 180), ("Eip", W.DWORD), ("SegCs", W.DWORD),
                ("EFlags", W.DWORD), ("Esp", W.DWORD), ("_b", C.c_byte * 516)]


def proto(name, res, *args):
    fn = getattr(k32, name)
    fn.restype, fn.argtypes = res, list(args)
    return fn


OpenProcess = proto("OpenProcess", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
OpenThread = proto("OpenThread", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
CloseHandle = proto("CloseHandle", W.BOOL, W.HANDLE)
ReadMem = proto("ReadProcessMemory", W.BOOL, W.HANDLE, C.c_void_p, C.c_void_p, C.c_size_t, C.c_void_p)
WriteMem = proto("WriteProcessMemory", W.BOOL, W.HANDLE, C.c_void_p, C.c_void_p, C.c_size_t, C.c_void_p)
Flush = proto("FlushInstructionCache", W.BOOL, W.HANDLE, C.c_void_p, C.c_size_t)
Protect = proto("VirtualProtectEx", W.BOOL, W.HANDLE, C.c_void_p, C.c_size_t, W.DWORD, C.c_void_p)
Attach = proto("DebugActiveProcess", W.BOOL, W.DWORD)
Detach = proto("DebugActiveProcessStop", W.BOOL, W.DWORD)
KillOnExit = proto("DebugSetProcessKillOnExit", W.BOOL, W.BOOL)
WaitEvent = proto("WaitForDebugEvent", W.BOOL, C.c_void_p, W.DWORD)
Continue = proto("ContinueDebugEvent", W.BOOL, W.DWORD, W.DWORD, W.DWORD)
FinalPath = proto("GetFinalPathNameByHandleW", W.DWORD, W.HANDLE, W.LPWSTR, W.DWORD, W.DWORD)
_PREFIX = "Wow64" if C.sizeof(C.c_void_p) == 8 else ""
GetContext = proto(_PREFIX + "GetThreadContext", W.BOOL, W.HANDLE, C.c_void_p)
SetContext = proto(_PREFIX + "SetThreadContext", W.BOOL, W.HANDLE, C.c_void_p)


class Tracer:
    def __init__(self, pid):
        self.pid = pid
        self.process = OpenProcess(0x1FFFFF, False, pid)
        self.core = 0
        self.modules = {}   # base -> pangalan ng DLL/exe
        self.sizes = {}
        self.last_exc = None
        self.points = {}    # address -> (orihinal na byte, pangalan, posisyon ng format)
        self.stepping = {}  # thread id -> address na ibabalik
        self.log = open(Path(__file__).with_name("trace.txt"), "w", encoding="utf-8")

    def out(self, text):
        print(text)
        self.log.write(text + "\n")
        self.log.flush()

    def read(self, address, size):
        buf = C.create_string_buffer(size)
        return buf.raw if ReadMem(self.process, address, buf, size, None) else b""

    def dword(self, address):
        data = self.read(address, 4)
        return struct.unpack("<I", data)[0] if len(data) == 4 else 0

    def cstring(self, address):
        out = b""
        while len(out) < 1024:
            chunk = self.read(address + len(out), 16) or self.read(address + len(out), 1)
            if not chunk:
                break
            out += chunk
            if b"\0" in chunk:
                break
        return out.split(b"\0")[0].decode("latin-1")

    def image_size(self, base):
        if base not in self.sizes:
            pe = self.dword(base + 0x3C)
            self.sizes[base] = self.dword(base + pe + 0x50) if 0 < pe < 0x1000 else 0
        return self.sizes[base]

    def where(self, address):
        for base, name in self.modules.items():
            if base <= address < base + self.image_size(base):
                return f"{name.rsplit(chr(92), 1)[-1]}+0x{address - base:x}"
        return f"0x{address:08x}"

    def log_exception(self, event):
        record = event.u.Exception.Record
        key = (record.Code, record.Address, event.u.Exception.FirstChance)
        if key == self.last_exc:
            return
        self.last_exc = key
        thread = OpenThread(0x1FFFFF, False, event.Tid)
        context = CONTEXT32()
        context.ContextFlags = 0x00010007
        GetContext(thread, C.byref(context))
        CloseHandle(thread)
        raw = bytes(context)
        label = SERIOUS.get(record.Code, "")
        chance = "first-chance" if event.u.Exception.FirstChance else "SECOND-CHANCE (crash)"
        self.out(f"!!! EXCEPTION 0x{record.Code:08X} {label} [{chance}] sa {self.where(record.Address or 0)}")
        if record.Code == 0xC0000005 and record.NumberParameters >= 2:
            kind = {0: "binasa", 1: "sinulatan", 8: "in-execute"}.get(record.Information[0], "?")
            self.out(f"    {kind} ang address 0x{record.Information[1]:08x}")
        regs = " ".join(f"{n}={struct.unpack_from('<I', raw, o)[0]:08x}" for n, o in REGS)
        self.out(f"    eip={context.Eip:08x} esp={context.Esp:08x} {regs}")
        stack = self.read(context.Esp, 4096)
        calls = []
        for (value,) in struct.iter_unpack("<I", stack[: len(stack) // 4 * 4]):
            place = self.where(value)
            if place.startswith("0x"):
                continue
            before = self.read(value - 5, 5)
            if before[:1] == b"\xe8" or before[3:4] == b"\xff" or before[4:5] == b"\xff":
                calls.append(place)
        self.out(f"    tinawag mula: {', '.join(calls[:20])}")

    def write_byte(self, address, value):
        old = W.DWORD()
        Protect(self.process, address, 1, 0x40, C.byref(old))
        WriteMem(self.process, address, bytes([value]), 1, None)
        Protect(self.process, address, 1, old.value, C.byref(old))
        Flush(self.process, address, 1)

    def add_point(self, address, name, position):
        if not address or address in self.points:
            return
        original = self.read(address, 1)
        if original:
            self.points[address] = (original[0], name, position)
            self.write_byte(address, 0xCC)

    def install(self):
        for rva, (name, position) in INTERNAL.items():
            if self.read(self.core + rva, 3) != b"\x55\x8b\xec":
                self.out(f"[babala] iba ang build ng core.dll sa {name}; nilaktawan")
                continue
            self.add_point(self.core + rva, name, position)
        for rva, (name, position) in IMPORTS.items():
            self.add_point(self.dword(self.core + rva), name, position)
        self.out(f"Handa na ({len(self.points)} breakpoint). Pindutin ang Start game, tapos Ctrl+C dito.")

    def format(self, esp, position):
        if position is None:  # DevMsg(level, fmt) o DevMsg(fmt)
            position = 2 if self.dword(esp + 4) < 16 else 1
        fmt = self.cstring(self.dword(esp + 4 * position))
        slot = [esp + 4 * (position + 1)]

        def take(match):
            spec, kind = match.group(0), match.group(1)
            if kind == "%":
                return "%"
            clean = re.sub(r"(hh|h|ll|l|I64|z)(?=[a-zA-Z]$)", "", spec)
            if kind in "fFgGeE":
                value = struct.unpack("<d", self.read(slot[0], 8) or bytes(8))[0]
                slot[0] += 8
            else:
                value = self.dword(slot[0])
                slot[0] += 4
                if kind == "s":
                    value = self.cstring(value)
                elif kind in "di" and value >= 0x80000000:
                    value -= 1 << 32
                elif kind == "c":
                    value = chr(value & 0xFF)
                elif kind == "p":
                    clean = "0x%08x"
            try:
                return clean % value
            except (TypeError, ValueError):
                return spec

        return re.sub(r"%[-+ #0]*\d*(?:\.\d+)?(?:hh|h|ll|l|I64|z)?([a-zA-Z%])", take, fmt)

    def hit(self, address, tid, context):
        _original, name, position = self.points[address]
        if position == 0:  # disconnect: ipakita kung sino ang tumawag
            stack = self.read(context.Esp, 2048)
            calls = []
            for (value,) in struct.iter_unpack("<I", stack[: len(stack) // 4 * 4]):
                rva = value - self.core
                if 0x1000 < rva < 0x29A000 and self.read(value - 5, 1) == b"\xe8":
                    calls.append(f"core+0x{rva:x}")
            self.out(f"*** {name} *** tinawag mula: {', '.join(calls[:12])}")
        else:
            text = self.format(context.Esp, position).rstrip()
            if text:
                self.out(f"[{name}] {text}")

    def on_exception(self, event):
        record = event.u.Exception.Record
        address, code, tid = record.Address or 0, record.Code, event.Tid
        ours = code in BREAKPOINTS and address in self.points
        step = code in SINGLE_STEPS and tid in self.stepping
        if not ours and not step:
            if code in BREAKPOINTS:
                if self.core and not self.points:
                    self.install()
                return DBG_CONTINUE
            if code in SERIOUS or not event.u.Exception.FirstChance:
                try:
                    self.log_exception(event)
                except Exception as exc:
                    self.out(f"[tracer] {exc!r}")
            return DBG_NOT_HANDLED
        thread = OpenThread(0x1FFFFF, False, tid)
        context = CONTEXT32()
        context.ContextFlags = 0x00010003
        GetContext(thread, C.byref(context))
        if ours:
            try:
                self.hit(address, tid, context)
            except Exception as exc:  # huwag iwang nakahinto ang game
                self.out(f"[tracer] {exc!r}")
            self.write_byte(address, self.points[address][0])
            context.Eip = address
            context.EFlags |= 0x100  # isang instruction lang, tapos ibalik ang breakpoint
            self.stepping[tid] = address
            SetContext(thread, C.byref(context))
        else:
            self.write_byte(self.stepping.pop(tid), 0xCC)
        CloseHandle(thread)
        return DBG_CONTINUE

    def run(self):
        if not Attach(self.pid):
            raise SystemExit(f"Hindi maka-attach (error {C.get_last_error()}). Run as administrator ba ang CMD?")
        KillOnExit(False)
        event = DEBUG_EVENT()
        try:
            while True:
                if not WaitEvent(C.byref(event), 200):
                    continue
                status = DBG_CONTINUE
                if event.Code == 1:
                    status = self.on_exception(event)
                elif event.Code == 6 and event.u.LoadDll.hFile:
                    name = C.create_unicode_buffer(1024)
                    FinalPath(event.u.LoadDll.hFile, name, 1024, 0)
                    self.modules[event.u.LoadDll.Base] = name.value
                    if name.value.lower().endswith("\\core.dll"):
                        self.core = event.u.LoadDll.Base
                        self.out(f"core.dll: {name.value}")
                    CloseHandle(event.u.LoadDll.hFile)
                Continue(event.Pid, event.Tid, status)
                if event.Code == 5:
                    code = struct.unpack("<I", bytes(event.u.raw)[:4])[0]
                    self.out(f"Nagsara ang game. (exit code 0x{code:08X})")
                    return
        except KeyboardInterrupt:
            self.out("Tumigil na. Tingnan ang trace.txt")
        finally:
            for address, (original, _n, _p) in self.points.items():
                self.write_byte(address, original)
            Detach(self.pid)
            self.log.close()


def main():
    listing = subprocess.run(["tasklist", "/fi", "imagename eq ks.exe", "/fo", "csv", "/nh"],
                             capture_output=True, text=True).stdout
    match = re.search(r'"ks\.exe","(\d+)"', listing, re.I)
    if not match:
        raise SystemExit("Hindi tumatakbo ang ks.exe. Buksan muna ang game.")
    Tracer(int(match.group(1))).run()


if __name__ == "__main__":
    sys.exit(main())
