"""Gumagawa ng .bsp_cache/<mapa>.col (collision para sa entity_engine.py) at map_spawns_2023.json
direkta mula sa mga worlds*.ksp. Hindi na kailangan ang extract_bsp_collision.ps1 o ang E:\\ path.

Gamit (Windows):
    python build_map_data.py C:\\KS_Work\\Game
    python build_map_data.py C:\\KS_Work\\Game tdm_hommage-dust2        (isang mapa lang)
Ilagay ang script sa folder ng server (katabi ng entity_engine.py). Kailangan ng numpy (pip install numpy).
Ang scan ng bawat malaking .ksp ay mga 30-60 segundo.

Paano gumagana: ang bawat .bsp sa .ksp ay naka-XOR sa isang byte na key (magkakaiba kada mapa).
Hinahanap ang 'VBSP' na naka-XOR, binabawi ang key, at binabasa ang mga lump.
"""
import json, os, re, struct, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
COL_LUMPS = (1, 5, 10, 14, 17, 18, 19)  # planes, nodes, leafs, models, leafbrushes, brushes, brushsides
SPAWN_CLASSES = ("info_player_terrorist", "info_player_counterterrorist", "info_player_start", "info_player_deathmatch")


def carve(ksp):
    a = np.memmap(ksp, dtype=np.uint8, mode="r")
    n = len(a) - 4
    # 'V'^'B' = 0x14, 'B'^'S' = 0x11, 'S'^'P' = 0x03 (hindi nagbabago kahit anong key)
    m = ((a[:n] ^ a[1:n + 1]) == 0x14) & ((a[1:n + 1] ^ a[2:n + 2]) == 0x11) & ((a[2:n + 2] ^ a[3:n + 3]) == 0x03)
    for i in np.nonzero(m)[0]:
        i = int(i)
        key = int(a[i]) ^ 0x56
        try:
            h = (a[i:i + 8 + 64 * 16] ^ key).tobytes()
            if struct.unpack_from("<i", h, 4)[0] not in (19, 20, 21):
                continue
            end = max(o + l for o, l, _, _ in (struct.unpack_from("<iiii", h, 8 + k * 16) for k in range(64)))
            if not 0 < end < 200_000_000:
                continue
            yield i, (a[i:i + end] ^ key).tobytes()
        except Exception:
            continue


def lumps_of(d):
    return [struct.unpack_from("<iiii", d, 8 + k * 16) for k in range(64)]


def guess_names(d, known):
    """Pangalan ng mapa mula sa 'maps/<pangalan>' na nasa loob ng bsp (pakfile/entities)."""
    found = {x.decode() for x in re.findall(rb"maps/([A-Za-z0-9_\-]+)[/.]", d)}
    return sorted(found & known) if known else sorted(found)


def make_col(d):
    L = lumps_of(d)
    out = []
    for lid in COL_LUMPS:
        off, ln, ver, fcc = L[lid]
        if fcc != 0:
            raise ValueError(f"lump {lid} is compressed")
        out.append(struct.pack("<iii", lid, ver, ln) + d[off:off + ln])
    return struct.pack("<4sii", b"BCOL", 1, len(out)) + b"".join(out)


def find_spawns(d):
    off, ln, _, _ = lumps_of(d)[0]
    ents = d[off:off + ln].decode("latin1", "ignore")
    spawns = []
    for block in re.findall(r"\{([^{}]*)\}", ents):
        kv = dict(re.findall(r'"([^"]+)"\s+"([^"]*)"', block))
        cls = kv.get("classname", "")
        if cls in SPAWN_CLASSES and "origin" in kv:
            x, y, z = (float(v) for v in kv["origin"].split()[:3])
            ang = [float(v) for v in kv.get("angles", "0 0 0").split()[:3]] + [0.0, 0.0, 0.0]
            spawns.append((SPAWN_CLASSES.index(cls), x, y, z, ang[1]))
    spawns.sort(key=lambda s: s[0])
    return spawns


def main():
    game = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
    only = set(sys.argv[2:])
    crcs = HERE / "map_crcs_2023.json"
    known = set(json.loads(crcs.read_text(encoding="utf-8-sig"))) if crcs.exists() else set()
    cache = HERE / ".bsp_cache"
    cache.mkdir(exist_ok=True)
    sp_file = HERE / "map_spawns_2023.json"
    spawns_out = json.loads(sp_file.read_text(encoding="utf-8-sig")) if sp_file.exists() else {}
    done = set()
    ksps = sorted(p for p in game.rglob("*.ksp") if p.name.lower().startswith("worlds"))
    if not ksps:
        raise SystemExit(f"Walang worlds*.ksp sa {game}")
    for ksp in ksps:
        print("scanning", ksp)
        for off, d in carve(ksp):
            names = guess_names(d, known)
            if not names:
                continue
            for name in names:
                if only and name not in only:
                    continue
                if name in done:
                    continue
                if len(names) > 1:
                    print(f"  ! {ksp.name}@{off}: maraming posibleng pangalan {names}, '{name}' ang kinuha")
                try:
                    col = make_col(d)
                except Exception as e:
                    print("  skip", name, e)
                    continue
                (cache / f"{name}.col").write_bytes(col)
                sp = find_spawns(d)
                if sp:
                    _, x, y, z, yaw = sp[0]
                    spawns_out[name] = [x, y, z, yaw]
                done.add(name)
                print(f"  {name}: collision ok ({len(col)//1024} KB), spawns={len(sp)}", spawns_out.get(name, ""))
                break
    sp_file.write_text(json.dumps(spawns_out, indent=1), encoding="utf-8")
    print(f"tapos: {len(done)} mapa -> .bsp_cache\\*.col at map_spawns_2023.json")
    if only:
        print("wala pa:", ", ".join(sorted(only - done)) or "none")


if __name__ == "__main__":
    main()
