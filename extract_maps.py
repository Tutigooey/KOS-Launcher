"""Binabasa ang worlds*.ksp, kinukuha ang lahat ng .bsp, at kinakalkula ang CRC ng bawat mapa.

Gamit (sa folder ng KS_Server):
    python extract_maps.py "C:\\...\\data\\worlds.ksp" ["...\\worlds2.ksp" "...\\worlds3.ksp"]
Kailangan: pip install pycryptodome
Lalabas: map_crcs_2023.json (pinagsama sa dati mong laman) at ang mga .bsp sa folder na .bsp_cache
"""
import base64, json, os, struct, sys, zlib
from Crypto.Cipher import AES

IV = b"01B55AEEAB9E88B3"
AAD = b"KillerSource Game File"
S2 = b"9Z6z55F2b44726617531XVG9Z1ecgB69"


def shifted_key(shift):
    out = bytearray()
    for c in S2:
        if 0x41 <= c <= 0x5A:
            out.append((c - 0x41 + shift) % 25 + 0x41)
        elif 0x61 <= c <= 0x7A:
            out.append((c - 0x61 + shift) % 25 + 0x61)
        else:
            out.append(c)
    return bytes(out[:32])


KEYS = [shifted_key(s) for s in range(25)]


def decrypt_name(ct_b64, tag_b64):
    ct, tag = base64.b64decode(ct_b64), base64.b64decode(tag_b64)
    for k in KEYS:
        c = AES.new(k, AES.MODE_GCM, nonce=IV)
        c.update(AAD)
        try:
            return c.decrypt_and_verify(ct, tag).decode("latin1")
        except ValueError:
            pass
    return None


def cstr(b, p):
    e = b.index(0, p)
    return b[p:e], e + 1


def read_entries(path):
    with open(path, "rb") as f:
        f.seek(0x3F)
        h = f.read(0x29)
        dir_ofs = struct.unpack_from("<I", h, 0x4F - 0x3F)[0]
        tail_ofs = struct.unpack_from("<I", h, 0x5B - 0x3F)[0]
        f.seek(dir_ofs)
        b = f.read(tail_ofs - dir_ofs)
    p, out = 4, []
    while p + 24 < len(b):
        off, size, _c, _d = struct.unpack_from("<IIII", b, p)
        tag = b[p + 16:p + 19]
        try:
            s1, q = cstr(b, p + 24)
            s2, q = cstr(b, q)
        except ValueError:
            break
        if size and s1 and s2:
            out.append((off, size, tag[::-1].decode("latin1").lower(), s1, s2))
        p = q + 5
    return out


def unxor(data):
    if data[:4] == b"VBSP":
        return data
    key = data[0] ^ ord("V")
    data = bytes(x ^ key for x in data)
    return data if data[:4] == b"VBSP" else None


def map_crc(data):
    crc = 0
    for i in range(64):
        off, length, _v, _f = struct.unpack_from("<iiii", data, 8 + i * 16)
        if i == 0 or length <= 0:
            continue
        crc = zlib.crc32(data[off:off + length], crc)
    # ang core.dll ay naghihintay ng baligtad (~) na halaga; tugma ito sa tdm_hommage-dust2 = 3653494028
    return (~crc) & 0xFFFFFFFF


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    here = os.path.dirname(os.path.abspath(__file__))
    out_json = os.path.join(here, "map_crcs_2023.json")
    cache = os.path.join(here, ".bsp_cache")
    os.makedirs(cache, exist_ok=True)
    try:
        crcs = json.load(open(out_json, encoding="utf-8"))
    except Exception:
        crcs = {}
    for path in sys.argv[1:]:
        with open(path, "rb") as f:
            for off, size, ext, s1, s2 in read_entries(path):
                if ext != "bsp":
                    continue
                name = decrypt_name(s1, s2)
                if not name:
                    continue
                name = name.lower()
                if name.endswith(".bsp"):
                    name = name[:-4]
                f.seek(off)
                data = unxor(f.read(size))
                if data is None:
                    print(f"[!] {name}: hindi VBSP pagkatapos i-XOR")
                    continue
                crcs[name] = map_crc(data)
                with open(os.path.join(cache, name + ".bsp"), "wb") as o:
                    o.write(data)
                print(f"{name}: {crcs[name]}")
    with open(out_json, "w", encoding="utf-8") as o:
        json.dump(dict(sorted(crcs.items())), o, indent=2)
    print(f"\nNasulat: {out_json} ({len(crcs)} mapa)")


if __name__ == "__main__":
    main()
