"""Kinakalkula ang Source map CRC ng isang .bsp para ilagay sa MAP_CRCS ng gameserver.py.

Gamit:  python bsp_crc.py tdm_hommage-dust2.bsp
Awtomatikong ina-undo ang single-byte XOR kapag hindi nagsisimula sa 'VBSP' ang file
(ganyan ang itsura ng raw na bsp sa loob ng .ksp; magkakaiba ang key kada mapa, hal. 0xC2, 0xEE).
"""
import os
import struct
import sys
import zlib

LUMP_ENTITIES = 0  # ito lang ang nilalaktawan ng core.dll


def map_crc(data: bytes) -> int:
    if data[:4] != b"VBSP":
        key = data[0] ^ ord("V")  # ang unang byte ay dapat 'V'
        data = bytes(b ^ key for b in data)
    if data[:4] != b"VBSP":
        raise SystemExit("Hindi ito valid na VBSP file")
    crc = 0
    for i in range(64):
        off, length, _ver, _fcc = struct.unpack_from("<iiii", data, 8 + i * 16)
        if i == LUMP_ENTITIES or length <= 0:
            continue
        crc = zlib.crc32(data[off:off + length], crc)
    return crc & 0xFFFFFFFF


MAP_NAME = "tdm_hommage-dust2"
SEARCH_DIRS = [r"C:\KS_Work", r"C:\KillerSource - Client - Backup"]


def find_maps() -> list:
    found = []
    for root in SEARCH_DIRS:
        for folder, _dirs, files in os.walk(root):
            found += [os.path.join(folder, f) for f in files if f.lower() == MAP_NAME + ".bsp"]
    return found


if __name__ == "__main__":
    paths = sys.argv[1:] or find_maps()
    if not paths:
        raise SystemExit(f"Walang nahanap na {MAP_NAME}.bsp sa: {', '.join(SEARCH_DIRS)}")
    for path in paths:
        with open(path, "rb") as f:
            c = map_crc(f.read())
        print(path)
        print(f'    "{MAP_NAME}": {c},  # 0x{c:08x}')
