"""Hinahanap ang tdm_hommage-dust2 sa loob ng worlds*.ksp at inilalagay ang tamang CRC sa gameserver.py.

Gamit (sa KS_Server folder):  python ksp_crc.py

Paano nakikilala ang mapa: kinukuwenta ang dating CRC (326092408, nilalaktawan ang lump 40)
ng bawat BSP. Ang tumugma ay iyon ang mapa, saka kinukuha ang tamang CRC (nilalaktawan ang lump 0).
Binabasa lang ang mga .ksp; walang binabago sa game.
"""
import re
import struct
import zlib
from pathlib import Path

DATA_DIR = Path(r"C:\KS_Work\Game\data")
MAP_NAME = "tdm_hommage-dust2"
OLD_CRC = 326092408
CHUNK = 8 * 1024 * 1024


def adjacent_xor(b: bytes) -> bytes:
    """b[i] ^ b[i+1]; pareho ang resulta kahit anong single-byte XOR key."""
    n = len(b) - 1
    return (int.from_bytes(b[:-1], "little") ^ int.from_bytes(b[1:], "little")).to_bytes(n, "little")


def find_bsps(data: bytes):
    """Lahat ng (posisyon, key) na may header ng BSP version 19 o 20."""
    needles = [adjacent_xor(b"VBSP" + struct.pack("<i", v)) for v in (19, 20)]
    hits = set()
    for start in range(0, len(data), CHUNK):
        part = data[start:start + CHUNK + 16]
        if len(part) < 8:
            continue
        diff = adjacent_xor(part)
        for needle in needles:
            i = diff.find(needle)
            while i != -1:
                hits.add((start + i, data[start + i] ^ ord("V")))
                i = diff.find(needle, i + 1)
    return sorted(hits)


def crc_skipping(data: bytes, pos: int, key: int, skip: int):
    table = bytes(i ^ key for i in range(256))
    header = data[pos:pos + 8 + 64 * 16].translate(table)
    if len(header) < 8 + 64 * 16:
        return None
    crc = 0
    for i in range(64):
        off, length, _ver, _fcc = struct.unpack_from("<iiii", header, 8 + i * 16)
        if i == skip or length <= 0:
            continue
        if off < 0 or pos + off + length > len(data):
            return None
        crc = zlib.crc32(data[pos + off:pos + off + length].translate(table), crc)
    return crc & 0xFFFFFFFF


def update_gameserver(path: Path, crc: int) -> bool:
    text = path.read_bytes()
    pattern = rb'("' + MAP_NAME.encode() + rb'": )\d+(,[^\r\n]*)'
    new, count = re.subn(pattern, rb"\g<1>%d,  # 0x%08x" % (crc, crc), text)
    if count != 1:
        return False
    path.write_bytes(new)
    return True


def main() -> None:
    files = sorted(DATA_DIR.glob("worlds*.ksp"))
    if not files:
        raise SystemExit(f"Walang worlds*.ksp sa {DATA_DIR}")
    total = 0
    for file in files:
        print(f"Binabasa ang {file.name} ...")
        data = file.read_bytes()
        for pos, key in find_bsps(data):
            total += 1
            if crc_skipping(data, pos, key, skip=40) != OLD_CRC:
                continue
            new_crc = crc_skipping(data, pos, key, skip=0)
            print(f"NAHANAP: {MAP_NAME} sa {file.name} (offset {pos}, key 0x{key:02x})")
            print(f"Bagong CRC: {new_crc}  (0x{new_crc:08x})")
            target = Path(__file__).resolve().parent / "gameserver.py"
            if target.exists() and update_gameserver(target, new_crc):
                print("Na-update na ang gameserver.py. I-restart ang run_match.py.")
            else:
                print("Hindi ko na-update ang gameserver.py; ilagay mo ang numero sa MAP_CRCS.")
            return
    print(f"Walang tumugma. Bilang ng BSP na nakita: {total}")


if __name__ == "__main__":
    main()
