"""Builds vm_anims.json (idle/draw sequence of every weapon viewmodel) and vm_attacks.json
(shoot, knife slash/stab, dash, reload, grenade and C4 sequences, for the server's viewmodel animations) by reading the .mdl files.

Usage (Windows):  python build_vm_anims.py C:\\KS_Work\\Game
Put it next to weapons_2023.json (optional) and give it the game folder. It looks at:
  * loose .mdl files in the folder (and sub folders)
  * .mdl files stored inside .ksp files (each one scrambled with its own one-byte XOR key)
Note: scanning a big .ksp takes 1-2 minutes.
Only version 48 models are read. Result: vm_anims.json and vm_attacks.json next to this script.
"""
import json, mmap, os, struct, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def parse_mdl(d):
    """d = bytes of an MDL (already decoded). Returns (name, idle, draw, secs) or None."""
    if d[:4] != b"IDST" or struct.unpack("<i", d[4:8])[0] != 48:
        return None
    name = d[12:76].split(b"\0")[0].decode("latin1")
    nla, laidx, nls, lsidx = struct.unpack("<4i", d[180:196])
    if not (0 < nls < 400):
        return None
    cs = lambda o: d[o:d.index(b"\0", o)].decode("latin1")
    anims = {}
    for k in range(nla):
        p = laidx + k * 100
        _, szn, fps, _, nf = struct.unpack("<iifii", d[p:p + 20])
        anims[cs(p + szn).lstrip("@")] = (fps, nf)
    idle = draw = None
    secs = 1.2
    seqs = []  # (index, label, activity, seconds) of every sequence
    anim_list = []
    for k in range(nla):
        p = laidx + k * 100
        _, szn, fps, _, nf = struct.unpack("<iifii", d[p:p + 20])
        anim_list.append((fps, nf))
    for k in range(nls):
        p = lsidx + k * 212
        _, szl, sza = struct.unpack("<3i", d[p:p + 12])
        lab, act = cs(p + szl), cs(p + sza)
        _nblends, aii = struct.unpack("<2i", d[p + 56:p + 64])
        ai = struct.unpack("<h", d[p + aii:p + aii + 2])[0] if 0 <= p + aii < len(d) - 2 else -1
        fps, nf = anim_list[ai] if 0 <= ai < len(anim_list) else (anims.get(lab) or (0, 0))
        flags = struct.unpack("<i", d[p + 12:p + 16])[0]
        seqs.append((k, lab, act, round(nf / fps, 3) if fps else 0.0, flags & 1))  # last = STUDIO_LOOPING
        if act == "ACT_VM_IDLE" and idle is None:
            idle = k
        if act == "ACT_VM_DRAW" and draw is None:
            draw = k
            a = anims.get(lab)
            if a and a[0]:
                secs = round(a[1] / a[0], 3)
    if draw is None:
        return None
    return name, (idle or 0), draw, secs, seqs, (idle or 0)


def attack_table(seqs, first=0):
    """Sequences for the animations: {kind: [[seq, seconds, looping], ...]}.
    kinds: primary / secondary / miss / dry (attacks), run, dash, enter_dash, leave_dash,
    reload, reload_start / reload_insert / reload_finish (shotguns), pullpin, throw (grenades).
    `first` is the idle sequence: the M4A1 has a silenced set in front of it, which is skipped for run/dash/reload."""
    by = lambda act, lo=0: [[k, t, lp] for k, _lab, a, t, lp in seqs if a.upper() == act and k >= lo]
    t = {}
    if by("ACT_VM_HITCENTER") or by("ACT_VM_HITCENTER2"):  # knife: left click = slash, right click = stab
        t["primary"] = by("ACT_VM_HITCENTER")
        t["secondary"] = by("ACT_VM_HITCENTER2")
        t["miss"] = by("ACT_VM_MISSCENTER")
    else:  # gun: the normal (not silenced) shoot sequences first, because the viewmodel starts without silencer
        t["primary"] = by("ACT_VM_PRIMARYATTACK") or by("ACT_VM_PRIMARYATTACK_SILENCED")
        t["dry"] = by("ACT_VM_DRYFIRE")[:1]
    for kind, act in (("run", "ACT_VM_RUN"), ("dash", "ACT_VM_DASH"), ("enter_dash", "ACT_VM_ENTER_DASH"),
                      ("leave_dash", "ACT_VM_LEAVE_DASH"), ("pullpin", "ACT_VM_PULLPIN"), ("throw", "ACT_VM_THROW")):
        t[kind] = by(act, first)[:1]
    if by("ACT_SHOTGUN_RELOAD_START"):
        t["reload_start"] = by("ACT_SHOTGUN_RELOAD_START")[:1]
        t["reload_insert"] = by("ACT_VM_RELOAD", first)[:1]
        t["reload_finish"] = by("ACT_SHOTGUN_RELOAD_FINISH")[:1]
    else:
        t["reload"] = by("ACT_VM_RELOAD", first)[:1]
    return {k: v for k, v in t.items() if v}


def carve_ksp(path, found, attacks):
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        for key in range(256):  # every model has its own single-byte XOR key (0 = not scrambled)
            needle = bytes(b ^ key for b in b"IDST")
            pos = 0
            while True:
                i = mm.find(needle, pos)
                if i < 0:
                    break
                pos = i + 4
                try:
                    head = bytes(x ^ key for x in mm[i:i + 80])
                    if struct.unpack("<i", head[4:8])[0] != 48:
                        continue
                    length = struct.unpack("<i", head[76:80])[0]
                    if not (0 < length < 80_000_000):
                        continue
                    r = parse_mdl(bytes(x ^ key for x in mm[i:i + length]))
                    if r:
                        stem = Path(r[0].replace("\\", "/")).stem.lower()
                        found[stem] = r[1:4]
                        attacks[stem] = attack_table(r[4], r[5])
                except Exception:
                    pass


def main():
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
    found = {}
    attacks = {}
    for dp, _, files in os.walk(root):
        for fn in files:
            p = Path(dp) / fn
            low = fn.lower()
            try:
                if low.endswith(".mdl"):
                    r = parse_mdl(p.read_bytes())
                    if r:
                        found[p.stem.lower()] = r[1:4]
                        attacks[p.stem.lower()] = attack_table(r[4], r[5])
                elif low.endswith(".ksp"):
                    print("scanning", p)
                    carve_ksp(p, found, attacks)
            except Exception as e:
                print("skip", p, e)
    want = set()
    cat = HERE / "weapons_2023.json"
    if cat.exists():
        for w in json.loads(cat.read_text(encoding="utf-8-sig")).values():
            want.add(Path(w["v_mdl"]).stem.lower())
    out = {k: list(v) for k, v in sorted(found.items()) if k.startswith("v_")}
    if not out:  # wrong folder: keep the existing json files instead of overwriting them with {}
        sys.exit(f"no viewmodels found in {root.resolve()} - nothing written. Give the game folder.")
    (HERE / "vm_anims.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    atk = {k: attacks[k] for k in out if attacks.get(k)}
    (HERE / "vm_attacks.json").write_text(json.dumps(atk, indent=1), encoding="utf-8")
    print(f"wrote vm_anims.json with {len(out)} viewmodels, vm_attacks.json with {len(atk)}")
    if want:
        print("still missing:", ", ".join(sorted(want - set(out))) or "none")


if __name__ == "__main__":
    main()
