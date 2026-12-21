"""Source Engine (KillerSource 2023) Entity, SendTable, UserCmd & BSP Physics Engine.

All bit-widths, struct offsets, and table hierarchies verified directly against:
  - E:\\KillerSource2023\\bin\\core.dll (SendTable @ 0x10034a70, BuildHierarchy @ 0x1002d040,
    ReadFieldIndex @ 0x1002c250, ReadDeltaHeader @ 0x100b3cc0, ReadEnterPVS @ 0x100ce2b0)
  - E:\\KillerSource2023\\bin\\game.dll (VClient015->GetAllClasses(), RecvProxy_IntToEHandle @ 0x1012d550)
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SERVER_DIR = Path(__file__).resolve().parent
BSP_CACHE_DIR = SERVER_DIR / ".bsp_cache"
BSP_EXTRACT_SCRIPT = SERVER_DIR / "extract_bsp_collision.ps1"
POWERSHELL_32 = Path(r"C:\Windows\SysWOW64\WindowsPowerShell\v1.0\powershell.exe")

# SendProp types (verified in core.dll g_PropTypeFns @ 0x1035b25c)
DPT_INT = 0
DPT_FLOAT = 1
DPT_VECTOR = 2
DPT_STRING = 3
DPT_ARRAY = 4
DPT_DATATABLE = 5

# SendProp flags (verified in core.dll @ 0x10034cd0..0x100350c0)
SPROP_UNSIGNED = 1 << 0
SPROP_COORD = 1 << 1
SPROP_NOSCALE = 1 << 2
SPROP_EXCLUDE = 1 << 6
SPROP_INSIDEARRAY = 1 << 8

# Networked EHANDLE (verified in game.dll RecvProxy_IntToEHandle @ 0x1012d550)
INVALID_EHANDLE = 0x1FFFFF

# Source movement & button constants
IN_ATTACK = 1 << 0
IN_ATTACK2 = 1 << 11  # right mouse button (knife stab)
IN_JUMP = 1 << 1
IN_DUCK = 1 << 2
IN_FORWARD = 1 << 3
IN_BACK = 1 << 4
IN_MOVELEFT = 1 << 9
IN_MOVERIGHT = 1 << 10
IN_SPEED = 1 << 17  # +speed = IN_Run key (V): run / dash
IN_SLOWWALK = 1 << 25  # +swalk = IN_SlowWalk key (Shift)
IN_RELOAD = 1 << 13
IN_ALT1 = 1 << 14
IN_ALT2 = 1 << 15
IN_WALK = 1 << 18
BUTTON_NAMES = {0: "ATTACK", 1: "JUMP", 2: "DUCK", 3: "FORWARD", 4: "BACK", 5: "USE", 6: "CANCEL", 7: "LEFT",
                8: "RIGHT", 9: "MOVELEFT", 10: "MOVERIGHT", 11: "ATTACK2", 12: "RUN", 13: "RELOAD", 14: "ALT1",
                15: "ALT2", 16: "SCORE", 17: "SPEED", 18: "WALK", 19: "ZOOM", 20: "WEAPON1", 21: "WEAPON2",
                22: "BULLRUSH"}


def _button_names(mask: int) -> str:
    return "+".join(n for b, n in BUTTON_NAMES.items() if mask & (1 << b)) or "-"

FL_ONGROUND = 1 << 0
FL_DUCKING = 1 << 1
FL_CLIENT = 1 << 7

MOVETYPE_WALK = 2

# BSP collision mask: CONTENTS_SOLID(1) | WINDOW(2) | GRATE(8) | MOVEABLE(0x4000) | PLAYERCLIP(0x10000)
MASK_PLAYERSOLID = 0x1400B
DIST_EPSILON = 0.03125


def make_ehandle(ent_index: int, serial: int = 1) -> int:
    if ent_index < 0:
        return INVALID_EHANDLE
    return ((serial & 0x3FF) << 11) | (ent_index & 0x7FF)


def q_log2(val: int) -> int:
    ans = 0
    v = val >> 1
    while v > 0:
        ans += 1
        v >>= 1
    return ans


def _load_json(filename: str) -> dict:
    p = SERVER_DIR / filename
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            print(f"[ENT !] Failed loading {filename}: {exc}")
    return {}


MAP_SPAWNS: Dict[str, List[float]] = _load_json("map_spawns_2023.json")
WEAPONS_CATALOG: Dict[str, Dict[str, Any]] = _load_json("weapons_2023.json")


# ---------------------------------------------------------------------------
# Viewmodel switch (draw) animation
# ---------------------------------------------------------------------------
# key = viewmodel file name without folder/extension, value = (idle_seq, draw_seq, draw_seconds)
# Sequence numbers are the index of the sequence inside the .mdl (ACT_VM_IDLE / ACT_VM_DRAW).
VM_ANIMS_VERIFIED: Dict[str, Tuple[int, int, float]] = {
    "v_snip_awp2": (0, 6, 1.033),     # read from weapons.ksp (awp_idle / awp_draw)
    "v_rifledefault": (0, 8, 1.267),  # read from weapons.ksp (k2_idle / k2_draw)
    "v_knife_kor": (0, 2, 1.567),     # read from weapons.ksp (idle / draw)
    "v_snip_g22": (0, 7, 1.033),      # read from weapons.ksp (idle1 / draw)
    "v_snip_awp": (0, 6, 1.033),      # confirmed working in game (same layout as v_snip_awp2)
}
# GUESSES: these models could not be read from the .ksp files; copied from the closest model.
# If the wrong animation plays, fix the numbers here or in vm_anims.json.
VM_ANIMS_GUESS: Dict[str, Tuple[int, int, float]] = {
    # (empty) v_knifenew / v_knifedefault guess of seq 2 played the run/dash animation, so it was removed
}
VM_ANIM_USE_GUESS = True
# Probe mode (set env KS_VM_PROBE=1 before starting the server): after you switch to a weapon the viewmodel
# automatically plays sequence 0, then 1, 2, 3 ... (one every VM_PROBE_SECONDS) and prints each number in the
# console. Watch for the "pull out weapon" animation, note the number printed at that moment, and put it in
# vm_anims.json.
VM_PROBE = os.environ.get("KS_VM_PROBE", "") not in ("", "0")
VM_PROBE_MAX = 30
VM_PROBE_SECONDS = 2.5
VM_DEFAULT_DRAW_SECONDS = 1.2  # used when vm_anims.json only gives [idle, draw]
VM_ANIM_BLOCK_FIRE = True  # delay m_flNextPrimaryAttack until the draw animation ends

# --- Attack / recoil animations -------------------------------------------------------------------------------
# The shoot, knife slash and knife stab sequences come from vm_attacks.json (made by build_vm_anims.py).
VM_ATTACK_ANIMS = True
VM_ANIM_LOG = os.environ.get("KS_VM_LOG", "") not in ("", "0")  # print every attack animation
# (v_mdl name prefix, automatic?, seconds between shots). The first matching prefix wins.
# GUESSES (the weapon scripts with the real fire rates are not read yet): change the numbers if a gun feels wrong.
# automatic = True  -> keeps playing while the left mouse button is held
# automatic = False -> one animation per click
VM_FIRE_POLICY: List[Tuple[str, bool, float]] = [
    ("v_snip_awp", False, 1.45), ("v_snip_m40a3", False, 1.45), ("v_snip_lrs2", False, 1.45),
    ("v_snip_m95", False, 1.5), ("v_snip_", False, 0.3),
    ("v_pist_deagle", False, 0.3), ("v_pist_magnum44", False, 0.45), ("v_pist", False, 0.15),
    ("v_shot_", False, 0.85),
    ("v_smg_usas12", True, 0.2), ("v_smg_", True, 0.08), ("v_mach_", True, 0.09), ("v_rif", True, 0.1),
    ("v_c4", False, 2.4), ("v_bomb", False, 1.8),
]
VM_DASH_ANIMS = True          # Run key (V) while moving: enterdash -> dash -> leavedash
VM_DASH_MIN_SPEED = 60.0      # units/s on the ground before it counts as dashing
# Dash is the IN_Run key (V by default), traced in game.dll: +speed sets 0x20000, +swalk (Shift) sets 0x2000000.
# Run speed (V). game.dll: energy >= 500 needed to start, sidemove is limited to 0.56 * maxspeed while running.
# The run speed itself is NOT found in game.dll: 320 is a GUESS, change it with  set KS_RUN_SPEED=350
WALK_SPEED = 250.0


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw, 0) if raw else default
    except ValueError:
        return default


VM_DASH_MASK = _env_int("KS_DASH_MASK", IN_SPEED)
RUN_SPEED = float(_env_int("KS_RUN_SPEED", 320))
VM_BTN_LOG = os.environ.get("KS_BTN_LOG", "") not in ("", "0")  # print every change of the pressed buttons
VM_RELOAD_ANIMS = True        # R key (animation only, the ammo count is not changed)
VM_GRENADE_ANIMS = True       # left click holds the pin (pullpin), releasing it plays the throw, then the next one is drawn
VM_KNIFE_SLASH_SECONDS = 0.5  # left click, time before the next slash
VM_KNIFE_STAB_SECONDS = 1.0   # right click, time before the next stab


def _load_vm_anims() -> Dict[str, Tuple[int, int, float]]:
    table: Dict[str, Tuple[int, int, float]] = {}
    if VM_ANIM_USE_GUESS:
        table.update(VM_ANIMS_GUESS)
    table.update(VM_ANIMS_VERIFIED)
    # Optional override file: {"v_snip_awp": [0, 6, 1.033], ...}
    for k, v in _load_json("vm_anims.json").items():
        try:
            secs = float(v[2]) if len(v) > 2 else VM_DEFAULT_DRAW_SECONDS
            table[str(k).lower()] = (int(v[0]), int(v[1]), secs)
        except Exception:
            print(f"[ENT !] vm_anims.json: bad entry {k!r}: {v!r}")
    return table


VM_ANIMS: Dict[str, Tuple[int, int, float]] = _load_vm_anims()


def get_vm_anim(v_mdl: str) -> Optional[Tuple[int, int, float]]:
    key = (v_mdl or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    if key.endswith(".mdl"):
        key = key[:-4]
    return VM_ANIMS.get(key)


def _load_vm_attacks() -> Dict[str, Dict[str, List[Tuple[int, float, bool]]]]:
    """vm_attacks.json: {viewmodel: {kind: [[sequence, seconds, looping], ...]}}"""
    table: Dict[str, Dict[str, List[Tuple[int, float, bool]]]] = {}
    for k, v in _load_json("vm_attacks.json").items():
        try:
            table[str(k).lower()] = {
                kind: [(int(e[0]), float(e[1]), bool(e[2]) if len(e) > 2 else False) for e in lst]
                for kind, lst in v.items() if lst
            }
        except Exception:
            print(f"[ENT !] vm_attacks.json: bad entry {k!r}")
    return table


VM_ATTACKS: Dict[str, Dict[str, List[Tuple[int, float, bool]]]] = _load_vm_attacks()


def _vm_key(v_mdl: str) -> str:
    key = (v_mdl or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return key[:-4] if key.endswith(".mdl") else key


def get_vm_attacks(v_mdl: str) -> Dict[str, List[Tuple[int, float, bool]]]:
    return VM_ATTACKS.get(_vm_key(v_mdl), {})


def get_fire_policy(v_mdl: str) -> Optional[Tuple[bool, float]]:
    key = _vm_key(v_mdl)
    for prefix, auto, interval in VM_FIRE_POLICY:
        if key.startswith(prefix):
            return auto, interval
    return None


def get_map_spawn(map_name: str) -> Tuple[float, float, float, float]:
    key = (map_name or "").strip()
    sp = MAP_SPAWNS.get(key) or MAP_SPAWNS.get(key.lower())
    if sp and len(sp) >= 4:
        return float(sp[0]), float(sp[1]), float(sp[2]), float(sp[3])
    return 0.0, 0.0, 64.0, 0.0


def get_account_loadout(player_name: str) -> Tuple[str, List[Dict[str, Any]]]:
    """Read player's equipped uniform model and weapon items from accounts.json."""
    player_mdl = "models/player/m_uniform_machine_1.mdl"
    equipped_names: List[Tuple[int, str]] = []
    acc_path = SERVER_DIR / "accounts.json"
    if acc_path.exists():
        try:
            accounts = json.loads(acc_path.read_text(encoding="utf-8"))
            acct = accounts.get(player_name)
            if acct is None:
                for v in accounts.values():
                    if isinstance(v, dict) and v.get("strDisplayName") == player_name:
                        acct = v
                        break
            if isinstance(acct, dict):
                for item in acct.get("inventory", []):
                    if not (item.get("equipped") or item.get("eq")):
                        continue
                    cat = item.get("category", "")
                    iname = item.get("name", "")
                    if cat == "Appearance" and item.get("type") == 10 and iname:
                        player_mdl = f"models/player/{iname}.mdl"
                    elif cat == "Weapon" and iname in WEAPONS_CATALOG:
                        equipped_names.append((int(item.get("slot", 99)), iname))
        except Exception as exc:
            print(f"[ENT !] accounts.json loadout read error: {exc}")

    equipped_names.sort(key=lambda x: x[0])
    weapons: List[Dict[str, Any]] = []
    seen_slots = set()
    for _, wname in equipped_names:
        info = dict(WEAPONS_CATALOG[wname])
        info["item_name"] = wname
        weapons.append(info)
        seen_slots.add(info["slot"])

    # Ensure player always has at least primary, pistol, and knife if unequipped
    defaults = [
        (0, "awp_Undertow"),
        (0, "ak47"),
        (1, "deserteagle_2"),
        (1, "deserteagle"),
        (2, "knifenew_Chard"),
        (2, "knifedefault"),
    ]
    for dslot, dname in defaults:
        if dslot not in seen_slots and dname in WEAPONS_CATALOG:
            info = dict(WEAPONS_CATALOG[dname])
            info["item_name"] = dname
            weapons.append(info)
            seen_slots.add(dslot)

    weapons.sort(key=lambda w: w["slot"])
    return player_mdl, weapons[:5]


# ---------------------------------------------------------------------------
# Source BSP Hull Collider (VBSP v19/v20)
# ---------------------------------------------------------------------------


@dataclass
class TraceResult:
    fraction: float = 1.0
    endpos: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    normal: Tuple[float, float, float] = (0.0, 0.0, 1.0)
    startsolid: bool = False
    allsolid: bool = False


class BspCollider:
    _cache: Dict[str, Optional["BspCollider"]] = {}

    def __init__(self, col_bytes: bytes) -> None:
        magic, _bver, num_lumps = struct.unpack_from("<4sii", col_bytes, 0)
        if magic != b"BCOL":
            raise ValueError("Invalid BCOL header")
        lumps: Dict[int, Tuple[int, bytes]] = {}
        pos = 12
        for _ in range(num_lumps):
            lid, lver, llen = struct.unpack_from("<iii", col_bytes, pos)
            pos += 12
            lumps[lid] = (lver, col_bytes[pos : pos + llen])
            pos += llen

        # Lump 1: Planes (<fffif = 20B)
        p_raw = lumps[1][1]
        self.planes: List[Tuple[float, float, float, float]] = [
            struct.unpack_from("<ffff", p_raw, off)
            for off in range(0, len(p_raw), 20)
        ]

        # Lump 5: Nodes (32B: planenum i32, child0 i32, child1 i32)
        n_raw = lumps[5][1]
        self.nodes: List[Tuple[int, int, int]] = [
            struct.unpack_from("<iii", n_raw, off)
            for off in range(0, len(n_raw), 32)
        ]

        # Lump 10: Leafs (ver=1 -> 32B, ver=0 -> 56B; +24 firstleafbrush u16, +26 numleafbrushes u16)
        leaf_ver, l_raw = lumps[10]
        leaf_stride = 56 if (leaf_ver == 0 and len(l_raw) % 56 == 0 and len(l_raw) % 32 != 0) else 32
        if leaf_ver == 0 and len(l_raw) % 56 == 0 and (len(l_raw) // 56) > len(self.nodes):
            leaf_stride = 56
        self.leafs: List[Tuple[int, int, int]] = []
        for off in range(0, len(l_raw), leaf_stride):
            contents = struct.unpack_from("<i", l_raw, off)[0]
            first_lb, num_lb = struct.unpack_from("<HH", l_raw, off + 24)
            self.leafs.append((contents, first_lb, num_lb))

        # Lump 14: Models (48B: mins 3f, maxs 3f, origin 3f, headnode i32)
        m_raw = lumps[14][1]
        if len(m_raw) >= 48:
            vals = struct.unpack_from("<9fi", m_raw, 0)
            self.world_mins = (vals[0], vals[1], vals[2])
            self.world_maxs = (vals[3], vals[4], vals[5])
            self.headnode = vals[9]
        else:
            self.world_mins = (-16384.0, -16384.0, -16384.0)
            self.world_maxs = (16384.0, 16384.0, 16384.0)
            self.headnode = 0

        # Lump 17: LeafBrushes (u16)
        lb_raw = lumps[17][1]
        self.leafbrushes: Tuple[int, ...] = struct.unpack(f"<{len(lb_raw)//2}H", lb_raw)

        # Lump 18: Brushes (12B: firstside i32, numsides i32, contents i32)
        b_raw = lumps[18][1]
        self.brushes: List[Tuple[int, int, int]] = [
            struct.unpack_from("<iii", b_raw, off)
            for off in range(0, len(b_raw), 12)
        ]

        # Lump 19: BrushSides (8B: planenum u16, texinfo i16, dispinfo i16, bevel i16)
        bs_raw = lumps[19][1]
        self.brushsides: List[Tuple[int, int]] = [
            (struct.unpack_from("<H", bs_raw, off)[0], struct.unpack_from("<h", bs_raw, off + 6)[0])
            for off in range(0, len(bs_raw), 8)
        ]

    @classmethod
    def load_for_map(cls, map_name: str, game_dir: str = r"E:\KillerSource2023") -> Optional["BspCollider"]:
        if map_name in cls._cache:
            return cls._cache[map_name]
        BSP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        col_file = BSP_CACHE_DIR / f"{map_name}.col"
        if not col_file.exists() and BSP_EXTRACT_SCRIPT.exists() and POWERSHELL_32.exists():
            try:
                subprocess.run(
                    [
                        str(POWERSHELL_32),
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(BSP_EXTRACT_SCRIPT),
                        "-GameDir",
                        game_dir,
                        "-MapName",
                        map_name,
                        "-OutFile",
                        str(col_file),
                    ],
                    timeout=8,
                    check=False,
                    capture_output=True,
                )
            except Exception as exc:
                print(f"[BSP !] Extraction failed for {map_name}: {exc}")
        if col_file.exists():
            try:
                inst = cls(col_file.read_bytes())
                cls._cache[map_name] = inst
                print(
                    f"[BSP] Loaded collision for {map_name}: "
                    f"{len(inst.brushes)} brushes, bounds={inst.world_mins}..{inst.world_maxs}"
                )
                return inst
            except Exception as exc:
                print(f"[BSP !] Parse failed for {map_name}: {exc}")
        cls._cache[map_name] = None
        return None

    def _collect_brushes(
        self,
        node_idx: int,
        bmins: Tuple[float, float, float],
        bmaxs: Tuple[float, float, float],
        out: set,
    ) -> None:
        stack = [node_idx]
        planes = self.planes
        nodes = self.nodes
        leafs = self.leafs
        leafbrushes = self.leafbrushes
        while stack:
            idx = stack.pop()
            if idx < 0:
                _, first_lb, num_lb = leafs[-1 - idx]
                for i in range(first_lb, first_lb + num_lb):
                    out.add(leafbrushes[i])
                continue
            pnum, c0, c1 = nodes[idx]
            nx, ny, nz, dist = planes[pnum]
            # Fast AABB vs plane test
            d_max = (
                (bmaxs[0] if nx >= 0 else bmins[0]) * nx
                + (bmaxs[1] if ny >= 0 else bmins[1]) * ny
                + (bmaxs[2] if nz >= 0 else bmins[2]) * nz
            ) - dist
            d_min = (
                (bmins[0] if nx >= 0 else bmaxs[0]) * nx
                + (bmins[1] if ny >= 0 else bmaxs[1]) * ny
                + (bmins[2] if nz >= 0 else bmaxs[2]) * nz
            ) - dist
            if d_max >= -0.1:
                stack.append(c0)
            if d_min <= 0.1:
                stack.append(c1)

    def trace_box(
        self,
        start: Tuple[float, float, float],
        end: Tuple[float, float, float],
        mins: Tuple[float, float, float],
        maxs: Tuple[float, float, float],
    ) -> TraceResult:
        sx, sy, sz = start
        ex, ey, ez = end
        sweep_mins = (min(sx, ex) + mins[0] - 1.0, min(sy, ey) + mins[1] - 1.0, min(sz, ez) + mins[2] - 1.0)
        sweep_maxs = (max(sx, ex) + maxs[0] + 1.0, max(sy, ey) + maxs[1] + 1.0, max(sz, ez) + maxs[2] + 1.0)

        cand_brushes: set = set()
        self._collect_brushes(self.headnode, sweep_mins, sweep_maxs, cand_brushes)

        best_frac = 1.0
        best_norm = (0.0, 0.0, 1.0)
        start_solid = False
        all_solid = False

        planes = self.planes
        brushes = self.brushes
        brushsides = self.brushsides

        for b_idx in cand_brushes:
            first_side, num_sides, contents = brushes[b_idx]
            if not (contents & MASK_PLAYERSOLID) or num_sides <= 0:
                continue

            enter_frac = -1.0
            leave_frac = 1.0
            clip_norm = (0.0, 0.0, 1.0)
            gets_out = False
            starts_out = False
            hit = True

            for s_idx in range(first_side, first_side + num_sides):
                pnum, _bevel = brushsides[s_idx]
                nx, ny, nz, pdist = planes[pnum]
                # Expand plane by the box corner nearest the plane (mins for +n, maxs for -n)
                ofs_x = maxs[0] if nx < 0.0 else mins[0]
                ofs_y = maxs[1] if ny < 0.0 else mins[1]
                ofs_z = maxs[2] if nz < 0.0 else mins[2]
                dist = pdist - (ofs_x * nx + ofs_y * ny + ofs_z * nz)

                d1 = sx * nx + sy * ny + sz * nz - dist
                d2 = ex * nx + ey * ny + ez * nz - dist

                if d2 > 0.0:
                    gets_out = True
                if d1 > 0.0:
                    starts_out = True

                if d1 > 0.0 and (d2 >= DIST_EPSILON or d2 >= d1):
                    hit = False
                    break
                if d1 <= 0.0 and d2 <= 0.0:
                    continue

                if d1 > d2:
                    f = (d1 - DIST_EPSILON) / (d1 - d2)
                    if f < 0.0:
                        f = 0.0
                    if f > enter_frac:
                        enter_frac = f
                        clip_norm = (nx, ny, nz)
                else:
                    f = (d1 + DIST_EPSILON) / (d1 - d2)
                    if f > 1.0:
                        f = 1.0
                    if f < leave_frac:
                        leave_frac = f

            if not hit:
                continue

            if not starts_out:
                start_solid = True
                if not gets_out:
                    all_solid = True
                    best_frac = 0.0
                continue

            if enter_frac < leave_frac:
                if enter_frac > -1.0 and enter_frac < best_frac:
                    if enter_frac < 0.0:
                        enter_frac = 0.0
                    best_frac = enter_frac
                    best_norm = clip_norm

        end_pos = (
            sx + (ex - sx) * best_frac,
            sy + (ey - sy) * best_frac,
            sz + (ez - sz) * best_frac,
        )
        return TraceResult(
            fraction=best_frac,
            endpos=end_pos,
            normal=best_norm,
            startsolid=start_solid,
            allsolid=all_solid,
        )


# ---------------------------------------------------------------------------
# SendTable & Entity Snapshot Encoder
# ---------------------------------------------------------------------------


@dataclass
class PropSpec:
    name: str
    prop_type: int
    n_bits: int = 32
    flags: int = 0
    low_value: float = 0.0
    high_value: float = 0.0
    num_elements: int = 0
    sub_table: str = ""
    array_elem: Optional["PropSpec"] = None


@dataclass
class SendTableSpec:
    name: str
    props: List[PropSpec]
    needs_decoder: bool = False


class EntitySchema:
    """Minimal verified SendTable + ServerClass schema matching game.dll RecvTables 1:1."""

    def __init__(self, weapons: List[Dict[str, Any]]) -> None:
        self.tables: Dict[str, SendTableSpec] = {}
        self.table_order: List[str] = []
        self.server_classes: List[Tuple[int, str, str]] = []  # (class_id, class_name, dt_name)
        self._build_core_tables()
        self._build_weapon_tables(weapons)
        self.class_bits = q_log2(len(self.server_classes)) + 1
        self.flat_props: Dict[str, List[Tuple[str, PropSpec]]] = {}
        self.flat_index_map: Dict[str, Dict[str, int]] = {}
        for _, _, dt_name in self.server_classes:
            flat = self._flatten_table(dt_name, prefix="")
            self.flat_props[dt_name] = flat
            idx_map = {path: idx for idx, (path, _) in enumerate(flat)}
            if len(idx_map) != len(flat):
                raise ValueError(f"Duplicate flattened prop paths in {dt_name}")
            self.flat_index_map[dt_name] = idx_map

    def _add_table(self, name: str, props: List[PropSpec], needs_decoder: bool = False) -> None:
        if name not in self.tables:
            self.tables[name] = SendTableSpec(name=name, props=props, needs_decoder=needs_decoder)
            self.table_order.append(name)
        elif needs_decoder:
            self.tables[name].needs_decoder = True

    def _build_core_tables(self) -> None:
        # Shared base tables
        self._add_table(
            "DT_CollisionProperty",
            [
                PropSpec("m_vecMins", DPT_VECTOR, flags=SPROP_NOSCALE),
                PropSpec("m_vecMaxs", DPT_VECTOR, flags=SPROP_NOSCALE),
                PropSpec("m_nSolidType", DPT_INT, n_bits=3, flags=SPROP_UNSIGNED),
            ],
        )
        self._add_table(
            "DT_BaseEntity",
            [
                PropSpec("m_vecOrigin", DPT_VECTOR, flags=SPROP_NOSCALE),
                PropSpec("m_angRotation", DPT_VECTOR, flags=SPROP_NOSCALE),
                PropSpec("m_nModelIndex", DPT_INT, n_bits=11, flags=0),
                PropSpec("m_fEffects", DPT_INT, n_bits=10, flags=SPROP_UNSIGNED),
                PropSpec("m_iTeamNum", DPT_INT, n_bits=6, flags=0),
                PropSpec("m_hOwnerEntity", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED),
                PropSpec("moveparent", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED),
                PropSpec("movetype", DPT_INT, n_bits=4, flags=SPROP_UNSIGNED),
                PropSpec("m_Collision", DPT_DATATABLE, sub_table="DT_CollisionProperty"),
            ],
        )
        self._add_table(
            "DT_BaseAnimating",
            [
                PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BaseEntity"),
                PropSpec("m_nSequence", DPT_INT, n_bits=10, flags=0),
                PropSpec("m_nSkin", DPT_INT, n_bits=10, flags=0),
                PropSpec("m_nBody", DPT_INT, n_bits=10, flags=0),
                PropSpec("m_flPlaybackRate", DPT_FLOAT, flags=SPROP_NOSCALE),
            ],
        )
        self._add_table(
            "DT_BaseAnimatingOverlay",
            [PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BaseAnimating")],
        )
        self._add_table(
            "DT_BaseFlex",
            [PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BaseAnimatingOverlay")],
        )

        # 0. CWorld (DT_World)
        self._add_table(
            "DT_World",
            [
                PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BaseEntity"),
                PropSpec("m_WorldMins", DPT_VECTOR, flags=SPROP_NOSCALE),
                PropSpec("m_WorldMaxs", DPT_VECTOR, flags=SPROP_NOSCALE),
            ],
            needs_decoder=True,
        )

        # 1. CCSGameRulesProxy (DT_CSGameRulesProxy -> DT_CSGameRules)
        self._add_table(
            "DT_CSGameRules",
            [
                PropSpec("m_bFreezePeriod", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED),
                PropSpec("m_iRoundTime", DPT_INT, n_bits=16, flags=0),
                PropSpec("m_fRoundStartTime", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_flGameStartTime", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_iNumCTWins", DPT_INT, n_bits=16, flags=0),
                PropSpec("m_iNumTerroristWins", DPT_INT, n_bits=16, flags=0),
                PropSpec("m_iMaxGoals", DPT_INT, n_bits=16, flags=0),
                PropSpec("m_GameModeID", DPT_INT, n_bits=8, flags=0),
                PropSpec("m_bSkillEnabled", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED),
                PropSpec("m_iRoundWinStatus", DPT_INT, n_bits=8, flags=0),
            ],
        )
        self._add_table(
            "DT_CSGameRulesProxy",
            [PropSpec("cs_gamerules_data", DPT_DATATABLE, sub_table="DT_CSGameRules")],
            needs_decoder=True,
        )

        # 2. CCSTeam (DT_CSTeam -> DT_Team)
        self._add_table(
            "DT_Team",
            [
                PropSpec("m_iTeamNum", DPT_INT, n_bits=6, flags=0),
                PropSpec("m_iScore", DPT_INT, n_bits=16, flags=0),
                PropSpec("m_iRoundsWon", DPT_INT, n_bits=16, flags=0),
                PropSpec("m_szTeamname", DPT_STRING),
            ],
        )
        self._add_table(
            "DT_CSTeam",
            [PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_Team")],
            needs_decoder=True,
        )

        # 3. CCSPlayer (DT_CSPlayer)
        self._add_table(
            "DT_BCCLocalPlayerExclusive",
            [PropSpec("m_flNextAttack", DPT_FLOAT, flags=SPROP_NOSCALE)],
        )
        self._add_table(
            "m_hMyWeapons",
            [
                PropSpec(f"{i:03d}", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED)
                for i in range(6)
            ],
        )
        self._add_table(
            "DT_BaseCombatCharacter",
            [
                PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BaseFlex"),
                PropSpec("bcc_localdata", DPT_DATATABLE, sub_table="DT_BCCLocalPlayerExclusive"),
                PropSpec("m_hActiveWeapon", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED),
                PropSpec("m_hMyWeapons", DPT_DATATABLE, sub_table="m_hMyWeapons"),
            ],
        )
        self._add_table(
            "DT_Local",
            [
                PropSpec("m_iHideHUD", DPT_INT, n_bits=12, flags=SPROP_UNSIGNED),
                PropSpec("m_bDucked", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED),
                PropSpec("m_bDucking", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED),
                PropSpec("m_flFallVelocity", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_bDrawViewmodel", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED),
                PropSpec("m_bWearingSuit", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED),
                PropSpec("m_flStepSize", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_bAllowAutoMovement", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED),
            ],
        )
        self._add_table(
            "m_iAmmo",
            [
                PropSpec(f"{i:03d}", DPT_INT, n_bits=10, flags=SPROP_UNSIGNED)
                for i in range(16)
            ],
        )
        self._add_table(
            "DT_LocalPlayerExclusive",
            [
                PropSpec("m_Local", DPT_DATATABLE, sub_table="DT_Local"),
                PropSpec("m_vecViewOffset[0]", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_vecViewOffset[1]", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_vecViewOffset[2]", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_flFriction", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_iAmmo", DPT_DATATABLE, sub_table="m_iAmmo"),
                PropSpec("m_nTickBase", DPT_INT, n_bits=32, flags=0),
                PropSpec("m_hLastWeapon", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED),
                PropSpec("m_hGroundEntity", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED),
                PropSpec("m_vecVelocity[0]", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_vecVelocity[1]", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_vecVelocity[2]", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_flLaggedMovementValue", DPT_FLOAT, flags=SPROP_NOSCALE),
            ],
        )
        self._add_table(
            "DT_PlayerState",
            [PropSpec("deadflag", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED)],
        )
        vm_elem = PropSpec("m_hViewModel[0]", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED | SPROP_INSIDEARRAY)
        self._add_table(
            "DT_BasePlayer",
            [
                PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BaseCombatCharacter"),
                PropSpec("localdata", DPT_DATATABLE, sub_table="DT_LocalPlayerExclusive"),
                PropSpec("pl", DPT_DATATABLE, sub_table="DT_PlayerState"),
                PropSpec("m_iFOV", DPT_INT, n_bits=8, flags=SPROP_UNSIGNED),
                PropSpec("m_iDefaultFOV", DPT_INT, n_bits=8, flags=SPROP_UNSIGNED),
                PropSpec("m_iHealth", DPT_INT, n_bits=12, flags=0),
                PropSpec("m_lifeState", DPT_INT, n_bits=3, flags=SPROP_UNSIGNED),
                PropSpec("m_flMaxspeed", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_fFlags", DPT_INT, n_bits=16, flags=SPROP_UNSIGNED),
                PropSpec("m_iObserverMode", DPT_INT, n_bits=4, flags=SPROP_UNSIGNED),
                PropSpec("m_hObserverTarget", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED),
                vm_elem,
                PropSpec("m_hViewModel", DPT_ARRAY, num_elements=2, array_elem=vm_elem),
            ],
        )
        self._add_table(
            "DT_CSLocalPlayerExclusive",
            [
                PropSpec("m_flStamina", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_flVelocityModifier", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_vecOrigin", DPT_VECTOR, flags=SPROP_NOSCALE),
                PropSpec("m_bCanPlayerRun", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED),
                PropSpec("m_bCanPlayerJump", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED),
                PropSpec("game_character.m_iSex", DPT_INT, n_bits=4, flags=0),
                PropSpec("game_character.m_iCharacter", DPT_INT, n_bits=8, flags=0),
                PropSpec("m_Energy.m_nEnergyAmount", DPT_INT, n_bits=11, flags=SPROP_UNSIGNED),
            ],
        )
        self._add_table(
            "DT_CSPlayer",
            [
                PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BasePlayer"),
                PropSpec("cslocaldata", DPT_DATATABLE, sub_table="DT_CSLocalPlayerExclusive"),
                PropSpec("m_iPlayerState", DPT_INT, n_bits=4, flags=SPROP_UNSIGNED),
                PropSpec("m_iAccount", DPT_INT, n_bits=16, flags=0),
                PropSpec("m_iClass", DPT_INT, n_bits=6, flags=0),
                PropSpec("m_ArmorValue", DPT_INT, n_bits=8, flags=0),
                PropSpec("m_angEyeAngles[0]", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_angEyeAngles[1]", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_bHasHelmet", DPT_INT, n_bits=1, flags=SPROP_UNSIGNED),
                PropSpec("m_iMaxHealth", DPT_INT, n_bits=12, flags=0),
            ],
            needs_decoder=True,
        )

        # 3b. CCSPlayerResource (DT_CSPlayerResource -> DT_PlayerResource), arrays indexed by player slot "000"..
        res_specs = [
            ("m_iPing", 10, SPROP_UNSIGNED),
            ("m_iScore", 12, 0),
            ("m_iDeaths", 12, 0),
            ("m_bConnected", 1, SPROP_UNSIGNED),
            ("m_iTeam", 4, 0),
            ("m_bAlive", 1, SPROP_UNSIGNED),
            ("m_iHealth", 10, 0),
        ]
        for rname, rbits, rflags in res_specs:
            self._add_table(
                rname, [PropSpec(f"{i:03d}", DPT_INT, n_bits=rbits, flags=rflags) for i in range(17)]
            )
        self._add_table(
            "DT_PlayerResource",
            [PropSpec(rname, DPT_DATATABLE, sub_table=rname) for rname, _, _ in res_specs],
        )
        self._add_table(
            "DT_CSPlayerResource",
            [PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_PlayerResource")],
            needs_decoder=True,
        )

        # 4. CPredictedViewModel (DT_PredictedViewModel -> DT_BaseViewModel)
        self._add_table(
            "DT_BaseViewModel",
            [
                PropSpec("m_nModelIndex", DPT_INT, n_bits=11, flags=0),
                PropSpec("m_nSkin", DPT_INT, n_bits=10, flags=0),
                PropSpec("m_nBody", DPT_INT, n_bits=10, flags=0),
                PropSpec("m_nSequence", DPT_INT, n_bits=10, flags=0),
                PropSpec("m_nViewModelIndex", DPT_INT, n_bits=4, flags=SPROP_UNSIGNED),
                PropSpec("m_flPlaybackRate", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_fEffects", DPT_INT, n_bits=10, flags=SPROP_UNSIGNED),
                PropSpec("m_nAnimationParity", DPT_INT, n_bits=3, flags=SPROP_UNSIGNED),
                PropSpec("m_hWeapon", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED),
                PropSpec("m_hOwner", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED),
            ],
        )
        self._add_table(
            "DT_PredictedViewModel",
            [PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BaseViewModel")],
            needs_decoder=True,
        )

        # Shared weapon base tables
        self._add_table(
            "DT_LocalWeaponData",
            [
                PropSpec("m_iClip1", DPT_INT, n_bits=10, flags=0),
                PropSpec("m_iClip2", DPT_INT, n_bits=10, flags=0),
                PropSpec("m_iPrimaryAmmoType", DPT_INT, n_bits=8, flags=0),
                PropSpec("m_iSecondaryAmmoType", DPT_INT, n_bits=8, flags=0),
                PropSpec("m_nViewModelIndex", DPT_INT, n_bits=4, flags=SPROP_UNSIGNED),
            ],
        )
        self._add_table(
            "DT_LocalActiveWeaponData",
            [
                PropSpec("m_flNextPrimaryAttack", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_flNextSecondaryAttack", DPT_FLOAT, flags=SPROP_NOSCALE),
                PropSpec("m_flTimeWeaponIdle", DPT_FLOAT, flags=SPROP_NOSCALE),
            ],
        )
        self._add_table(
            "DT_BaseCombatWeapon",
            [
                PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BaseAnimating"),
                PropSpec("LocalWeaponData", DPT_DATATABLE, sub_table="DT_LocalWeaponData"),
                PropSpec("LocalActiveWeaponData", DPT_DATATABLE, sub_table="DT_LocalActiveWeaponData"),
                PropSpec("m_iViewModelIndex", DPT_INT, n_bits=11, flags=0),
                PropSpec("m_iWorldModelIndex", DPT_INT, n_bits=11, flags=0),
                PropSpec("m_iState", DPT_INT, n_bits=3, flags=SPROP_UNSIGNED),
                PropSpec("m_hOwner", DPT_INT, n_bits=21, flags=SPROP_UNSIGNED),
            ],
        )
        self._add_table(
            "DT_WeaponCSBase",
            [
                PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BaseCombatWeapon"),
                PropSpec("sting_weaponinfo.m_iStingItemIndex", DPT_INT, n_bits=32, flags=0),
            ],
        )

        self.server_classes = [
            (0, "CWorld", "DT_World"),
            (1, "CCSGameRulesProxy", "DT_CSGameRulesProxy"),
            (2, "CCSTeam", "DT_CSTeam"),
            (3, "CCSPlayer", "DT_CSPlayer"),
            (4, "CPredictedViewModel", "DT_PredictedViewModel"),
            (5, "CCSPlayerResource", "DT_CSPlayerResource"),
        ]

    def _build_weapon_tables(self, weapons: List[Dict[str, Any]]) -> None:
        # Intermediate weapon base chains verified in recvtables_2023.txt
        grenade_bases = {"DT_Snowball", "DT_HEGrenade", "DT_HEGrenadeDefault", "DT_Flashbang", "DT_SmokeGrenade"}
        seen_classes = {cname for _, cname, _ in self.server_classes}
        for w in weapons:
            bdt = w["base_dt"]
            if bdt in grenade_bases:
                self._add_table("DT_BaseCSGrenade", [PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_WeaponCSBase")])
                self._add_table(bdt, [PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_BaseCSGrenade")])
            else:
                self._add_table(bdt, [PropSpec("baseclass", DPT_DATATABLE, sub_table="DT_WeaponCSBase")])
            self._add_table(
                w["dt"],
                [PropSpec("baseclass", DPT_DATATABLE, sub_table=bdt)],
                needs_decoder=True,
            )
            if w["class"] not in seen_classes:
                cid = len(self.server_classes)
                self.server_classes.append((cid, w["class"], w["dt"]))
                seen_classes.add(w["class"])

    def _flatten_table(self, table_name: str, prefix: str) -> List[Tuple[str, PropSpec]]:
        """Exact match for core.dll SendTable_BuildHierarchy @ 0x1002d040:
        1. Recurse into all DPT_DataTable props in order.
        2. Append all local non-DataTable, non-INSIDEARRAY props in order.
        """
        spec = self.tables[table_name]
        out: List[Tuple[str, PropSpec]] = []
        local_props: List[Tuple[str, PropSpec]] = []
        for p in spec.props:
            if p.prop_type == DPT_DATATABLE:
                sub_prefix = prefix if p.name == "baseclass" else f"{prefix}{p.name}."
                out.extend(self._flatten_table(p.sub_table, sub_prefix))
            elif not (p.flags & SPROP_INSIDEARRAY):
                local_props.append((f"{prefix}{p.name}", p))
        out.extend(local_props)
        return out

    def class_id_of(self, class_name: str) -> int:
        for cid, cname, _ in self.server_classes:
            if cname == class_name:
                return cid
        raise KeyError(class_name)

    def build_send_table_msgs(self, bw_cls, svc_sendtable_id: int = 9) -> List[Any]:
        """One complete SVC_SendTable message (BitWriter) per table.
        Wire format verified: SVC_SendTable::WriteToBuffer @ 0x1007cbf0 and SendTable_ReadInfos @ 0x10034a70
        (name, 10b nProps, per prop: 5b type, name, 16b flags, then exclude/dt name | 10b elems | low,high,6b bits).
        """
        msgs: List[Any] = []
        for tname in self.table_order:
            tspec = self.tables[tname]
            tbw = bw_cls()
            tbw.write_string(tspec.name)
            tbw.write_ubitlong(len(tspec.props), 10)
            for p in tspec.props:
                tbw.write_ubitlong(p.prop_type, 5)
                tbw.write_string(p.name)
                tbw.write_ubitlong(p.flags, 16)
                if p.prop_type == DPT_DATATABLE or (p.flags & SPROP_EXCLUDE):
                    tbw.write_string(p.sub_table)
                elif p.prop_type == DPT_ARRAY:
                    tbw.write_ubitlong(p.num_elements, 10)
                else:
                    tbw.write_float(p.low_value)
                    tbw.write_float(p.high_value)
                    tbw.write_ubitlong(p.n_bits, 6)

            mbw = bw_cls()
            mbw.write_ubitlong(svc_sendtable_id, 5)
            mbw.write_bit(1 if tspec.needs_decoder else 0)
            mbw.write_word(tbw.num_bits())
            mbw.write_bits_from(tbw)
            msgs.append(mbw)
        return msgs

    def baseline_entries(self) -> List[Tuple[str, bytes]]:
        """instancebaseline entries: GetClassBaseline (0x100b3b70) Host_Errors if str(classID) is missing.
        ReadNextPropIndex (0x1002c250) stops on bit 0, so empty baseline starts with a 0 bit (0x00)."""
        return [(str(cid), b"\x00") for cid, _, _ in self.server_classes]

    def write_class_info(self, bw, svc_classinfo_id: int = 10) -> None:
        """Verified from SVC_ClassInfo::WriteToBuffer @ 0x1007dfd0 (create_on_client = 0)."""
        bw.write_ubitlong(svc_classinfo_id, 5)
        bw.write_short(len(self.server_classes))
        bw.write_bit(0)  # m_bCreateOnClient = 0 -> use our SVC_SendTables!
        for cid, cname, dt_name in self.server_classes:
            bw.write_ubitlong(cid, self.class_bits)
            bw.write_string(cname)
            bw.write_string(dt_name)

    def encode_entity_fields(self, bw, dt_name: str, values: Dict[str, Any]) -> None:
        idx_map = self.flat_index_map[dt_name]
        flat = self.flat_props[dt_name]
        indexed: List[Tuple[int, PropSpec, Any]] = []
        for k, v in values.items():
            if k in idx_map:
                fidx = idx_map[k]
                indexed.append((fidx, flat[fidx][1], v))
            else:
                raise KeyError(f"Unknown prop path {k!r} in {dt_name}")
        indexed.sort(key=lambda x: x[0])

        prev_idx = -1
        for fidx, pspec, val in indexed:
            delta_m1 = fidx - prev_idx - 1
            prev_idx = fidx
            bw.write_bit(1)  # ReadNextPropIndex (0x1002c2b0): 1 = more fields
            write_ubit_var(bw, delta_m1)
            write_prop_value(bw, pspec, val)
        bw.write_bit(0)  # ReadNextPropIndex (0x1002c2b0): 0 = end of field list


def write_ubit_var(bw, val: int) -> None:
    """Exact match for ReadFieldIndex (0x1002c250) & ReadDeltaHeader (0x100b3cc0) 2-bit selector."""
    v = val & 0xFFFFFFFF
    if v <= 0xF:
        bw.write_ubitlong(0, 2)
        bw.write_ubitlong(v, 4)
    elif v <= 0xFF:
        bw.write_ubitlong(1, 2)
        bw.write_ubitlong(v, 8)
    elif v <= 0xFFF:
        bw.write_ubitlong(2, 2)
        bw.write_ubitlong(v, 12)
    else:
        bw.write_ubitlong(3, 2)
        bw.write_ubitlong(v, 32)


def write_prop_value(bw, pspec: PropSpec, val: Any) -> None:
    pt = pspec.prop_type
    if pt == DPT_INT:
        bw.write_ubitlong(int(val) & ((1 << pspec.n_bits) - 1), pspec.n_bits)
    elif pt == DPT_FLOAT:
        bw.write_float(float(val))
    elif pt == DPT_VECTOR:
        x, y, z = val
        bw.write_float(float(x))
        bw.write_float(float(y))
        bw.write_float(float(z))
    elif pt == DPT_STRING:
        raw = str(val).encode("utf-8", errors="ignore")[:511]
        bw.write_ubitlong(len(raw), 9)
        bw.write_bytes(raw)
    elif pt == DPT_ARRAY:
        arr = list(val)
        len_bits = q_log2(pspec.num_elements) + 1
        bw.write_ubitlong(len(arr), len_bits)
        assert pspec.array_elem is not None
        for elem_val in arr:
            write_prop_value(bw, pspec.array_elem, elem_val)
    else:
        raise ValueError(f"Unsupported scalar prop type {pt}")


# ---------------------------------------------------------------------------
# Per-Client World / Player / Movement Simulation State
# ---------------------------------------------------------------------------


@dataclass
class UserCmd:
    command_number: int = 0
    tick_count: int = 0
    viewangles: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    forwardmove: float = 0.0
    sidemove: float = 0.0
    upmove: float = 0.0
    buttons: int = 0
    impulse: int = 0
    weaponselect: int = 0
    weaponsubtype: int = 0
    mousedx: int = 0
    mousedy: int = 0


def decode_clc_move(br) -> Tuple[int, int, List[UserCmd]]:
    """Exact bit-for-bit match for CInput::WriteUsercmdDeltaToBuffer verified on live seq=6..100."""
    n_new = br.read_ubitlong(4)
    n_bak = br.read_ubitlong(3)
    nbits = br.read_word()
    end_bit = br.bit_offset + nbits
    cmds: List[UserCmd] = []
    prev = UserCmd()
    for _ in range(n_bak + n_new):
        cmd = UserCmd(
            command_number=(br.read_ulong() if br.read_one_bit() else (prev.command_number + 1)),
            tick_count=(br.read_ulong() if br.read_one_bit() else (prev.tick_count + 1)),
            viewangles=list(prev.viewangles),
            forwardmove=prev.forwardmove,
            sidemove=prev.sidemove,
            upmove=prev.upmove,
            buttons=prev.buttons,
            impulse=prev.impulse,
            weaponselect=prev.weaponselect,
            weaponsubtype=prev.weaponsubtype,
            mousedx=prev.mousedx,
            mousedy=prev.mousedy,
        )
        for k in range(3):
            if br.read_one_bit():
                cmd.viewangles[k] = struct.unpack("<f", struct.pack("<I", br.read_ulong()))[0]
        if br.read_one_bit():
            cmd.forwardmove = struct.unpack("<f", struct.pack("<I", br.read_ulong()))[0]
        if br.read_one_bit():
            cmd.sidemove = struct.unpack("<f", struct.pack("<I", br.read_ulong()))[0]
        if br.read_one_bit():
            cmd.upmove = struct.unpack("<f", struct.pack("<I", br.read_ulong()))[0]
        if br.read_one_bit():
            cmd.buttons = br.read_ulong()
        if br.read_one_bit():
            cmd.impulse = br.read_byte()
        if br.read_one_bit():
            cmd.weaponselect = br.read_ubitlong(11)
            if br.read_one_bit():
                cmd.weaponsubtype = br.read_ubitlong(6)
        if br.read_one_bit():
            cmd.mousedx = br.read_short()
        if br.read_one_bit():
            cmd.mousedy = br.read_short()
        cmds.append(cmd)
        prev = cmd

    # Advance cleanly to exact end_bit in case of any padding
    if br.bit_offset < end_bit:
        br.bit_offset = end_bit
    return n_new, n_bak, cmds


class PlayerWorldState:
    """Manages active map spawn, BSP collision, equipped weapons, and entity state for a session."""

    # Entity index assignments:
    #   0: CWorld
    #   1: CCSPlayer (local player, player_slot = 0 -> ent 1)
    #   2: CPredictedViewModel
    #   3: CCSGameRulesProxy
    #   4: CCSTeam (TERRORIST = 2)
    #   5: CCSTeam (CT = 3)
    #   6+: Equipped __Cweapon_* entities
    # Indices 1..max_clients(16) are reserved for players, so non-player entities start at 17.
    ENT_WORLD = 0
    ENT_PLAYER = 1
    ENT_VIEWMODEL = 17
    ENT_GAMERULES = 18
    ENT_TEAM_T = 19
    ENT_TEAM_CT = 20
    ENT_PLAYER_RESOURCE = 21
    ENT_FIRST_WEAPON = 22
    TICK_INTERVAL = 1.0 / 66.0

    def __init__(self, map_name: str, player_name: str) -> None:
        self.map_name = map_name
        self.player_name = player_name
        self.collider = BspCollider.load_for_map(map_name)
        self.player_mdl, self.weapons = get_account_loadout(player_name)
        self.schema = EntitySchema(self.weapons)

        # Build modelprecache list (index 0 = "", index 1 = maps/<map>.bsp, 2+ = player & weapon mdls)
        self.models: List[str] = ["", f"maps/{map_name}.bsp"]
        self.model_indices: Dict[str, int] = {}
        for mdl in [self.player_mdl] + [m for w in self.weapons for m in (w["v_mdl"], w["w_mdl"])]:
            if mdl not in self.model_indices:
                self.model_indices[mdl] = len(self.models)
                self.models.append(mdl)

        sx, sy, sz, syaw = get_map_spawn(map_name)
        # Settle spawn point onto exact BSP floor if collider is available
        if self.collider is not None:
            tr = self.collider.trace_box((sx, sy, sz + 18.0), (sx, sy, sz - 128.0), (-16.0, -16.0, 0.0), (16.0, 16.0, 72.0))
            if not tr.allsolid and tr.fraction < 1.0:
                sz = tr.endpos[2]

        self.pos = [sx, sy, sz]
        self.vel = [0.0, 0.0, 0.0]
        self.angles = [0.0, syaw, 0.0]
        self.on_ground = True
        self.ducked = False
        self.running = False
        self.maxspeed = WALK_SPEED
        self.tick_base = 1
        self.last_cmd_num = 0
        self.prev_buttons = 0
        self.active_weapon_idx = 0  # index into self.weapons
        self.weapons_dirty = False
        # Viewmodel animation state (switch/draw animation)
        self.vm_parity = 0
        self.vm_draw_end_tick = 0
        self.vm_attack_end_tick = 0   # tick when the current attack animation is over (then back to idle)
        self.vm_next_attack_tick = 0  # tick when the next attack is allowed
        self.vm_attack_rr = 0         # rotates through shoot1/shoot2/shoot3 and midslash1/midslash2
        self.vm_action = ""           # "attack" | "reload" | "pin" | "throw" while a one-shot animation plays
        self.vm_queue: List[Tuple[int, float]] = []  # next steps of a shotgun reload
        self.vm_dash = 0              # 0 none, 1 enterdash, 2 dash, 3 leavedash
        self.vm_dash_end_tick = 0
        self.vm_gren = 0              # 0 none, 1 pin pulled (holding), 2 throwing
        self.vm_shots = 0             # shots since the last reload, decides the number of shotgun shells
        self.vm_probe_tick = 0
        self.last_weapon_ent: Optional[int] = None
        _a0 = get_vm_anim(self.weapons[0]["v_mdl"]) if self.weapons else None
        self.vm_seq = _a0[0] if _a0 else 0
        self.gender = 1
        self.char_type = 0
        try:
            accounts = json.loads((SERVER_DIR / "accounts.json").read_text(encoding="utf-8"))
            acct = accounts.get(player_name) or next(
                (v for v in accounts.values() if isinstance(v, dict) and v.get("strDisplayName") == player_name),
                {},
            )
            self.gender = int(acct.get("gender", 1))
            self.char_type = int(acct.get("char_type", 0))
        except Exception:
            pass

    def active_weapon_ent(self) -> int:
        return self.ENT_FIRST_WEAPON + self.active_weapon_idx

    def process_usercmds(self, n_new: int, cmds: List[UserCmd], dt: float = TICK_INTERVAL) -> None:
        # Process every command we haven't seen yet (backup cmds cover packet loss).
        for cmd in cmds:
            if cmd.command_number <= self.last_cmd_num:
                continue
            self.last_cmd_num = cmd.command_number
            self.tick_base += 1  # client prediction advances m_nTickBase by exactly 1 per command
            self.angles = list(cmd.viewangles)
            self._advance_vm_anim()

            # Weapon switching via weaponselect (entity index of selected weapon!)
            if cmd.weaponselect >= self.ENT_FIRST_WEAPON:
                w_slot = cmd.weaponselect - self.ENT_FIRST_WEAPON
                if 0 <= w_slot < len(self.weapons) and w_slot != self.active_weapon_idx:
                    self.last_weapon_ent = self.active_weapon_ent()
                    self.active_weapon_idx = w_slot
                    self.weapons_dirty = True
                    self._begin_draw()

            if VM_BTN_LOG and (cmd.buttons != self.prev_buttons or cmd.impulse != getattr(self, "_btn_log_impulse", 0)):
                self._btn_log_impulse = cmd.impulse
                print(f"[BTN] 0x{cmd.buttons:08x} {_button_names(cmd.buttons)} "
                      f"(new {_button_names(cmd.buttons & ~self.prev_buttons)}, "
                      f"released {_button_names(self.prev_buttons & ~cmd.buttons)}) "
                      f"impulse={cmd.impulse} fwd={cmd.forwardmove:.0f} side={cmd.sidemove:.0f}")
            self._handle_attack(cmd)
            self._simulate_step(cmd, dt)
            self.prev_buttons = cmd.buttons

    def _begin_draw(self) -> None:
        """Weapon was switched: restart the viewmodel on the draw sequence."""
        w = self.weapons[self.active_weapon_idx]
        anim = get_vm_anim(w["v_mdl"])
        self.vm_parity = (self.vm_parity + 1) & 7
        self.vm_attack_end_tick = 0
        self.vm_next_attack_tick = 0
        self.vm_action = ""
        self.vm_queue = []
        self.vm_dash = 0
        self.vm_dash_end_tick = 0
        self.vm_gren = 0
        self.vm_shots = 0
        if VM_PROBE:
            self.vm_seq = 0
            self.vm_draw_end_tick = 0
            self.vm_probe_tick = self.tick_base
            print(f"[VM PROBE] {w['v_mdl']} -> sequence 0")
            return
        if anim is None:
            self.vm_seq = 0
            self.vm_draw_end_tick = 0
            print(f"[VM ANIM] no draw sequence known for {w['v_mdl']} (add it to vm_anims.json)")
            return
        idle, draw, secs = anim
        self.vm_seq = draw
        self.vm_draw_end_tick = self.tick_base + int(math.ceil(secs / self.TICK_INTERVAL))
        print(f"[VM ANIM] switch -> {w['v_mdl']} draw seq={draw} for {secs:.2f}s parity={self.vm_parity}")

    def _advance_vm_anim(self) -> None:
        """When the draw animation is over, go back to the idle sequence."""
        if VM_PROBE:
            if self.tick_base - self.vm_probe_tick >= int(VM_PROBE_SECONDS / self.TICK_INTERVAL):
                self.vm_probe_tick = self.tick_base
                self.vm_seq = (self.vm_seq + 1) % (VM_PROBE_MAX + 1)
                self.vm_parity = (self.vm_parity + 1) & 7
                w = self.weapons[self.active_weapon_idx]
                print(f"[VM PROBE] {w['v_mdl']} -> sequence {self.vm_seq}")
            return
        if self.vm_draw_end_tick and self.tick_base >= self.vm_draw_end_tick:
            anim = get_vm_anim(self.weapons[self.active_weapon_idx]["v_mdl"])
            self.vm_draw_end_tick = 0
            if anim is not None:
                self.vm_seq = anim[0]
                self.vm_parity = (self.vm_parity + 1) & 7

    def _tick_count(self, secs: float) -> int:
        return int(math.ceil(secs / self.TICK_INTERVAL))

    def _vm_idle(self) -> None:
        anim = get_vm_anim(self.weapons[self.active_weapon_idx]["v_mdl"])
        if anim is not None:
            self.vm_seq = anim[0]
            self.vm_parity = (self.vm_parity + 1) & 7
        self.vm_action = ""
        self.vm_attack_end_tick = 0

    def _vm_play(self, kind: str, seq: int, secs: float) -> None:
        """Play a one-shot sequence; a new parity restarts it even if it is the same sequence number."""
        self.vm_seq = seq
        self.vm_parity = (self.vm_parity + 1) & 7
        self.vm_action = kind
        self.vm_attack_end_tick = self.tick_base + self._tick_count(secs)
        if VM_ANIM_LOG:
            print(f"[VM ANIM] {kind} seq={seq} {secs:.2f}s parity={self.vm_parity}")

    def _vm_dash_play(self, stage: int, entry: Tuple[int, float, bool]) -> None:
        seq, secs, looping = entry
        self.vm_dash = stage
        self.vm_seq = seq
        self.vm_parity = (self.vm_parity + 1) & 7
        # a looping sequence repeats on the client by itself, the others have to be restarted when they end
        self.vm_dash_end_tick = 0 if (stage == 2 and looping) else self.tick_base + self._tick_count(secs)
        if VM_ANIM_LOG:
            print(f"[VM ANIM] dash stage {stage} seq={seq} {secs:.2f}s loop={looping}")

    def _handle_attack(self, cmd: "UserCmd") -> None:
        """Viewmodel animations driven by the buttons: attack, reload, grenade, dash (V)."""
        if not VM_ATTACK_ANIMS or VM_PROBE or self.vm_draw_end_tick:
            return
        v_mdl = self.weapons[self.active_weapon_idx]["v_mdl"]
        tbl = get_vm_attacks(v_mdl)
        if not tbl:
            return
        now = self.tick_base
        buttons = cmd.buttons
        fire1 = bool(buttons & IN_ATTACK)
        fresh1 = fire1 and not (self.prev_buttons & IN_ATTACK)
        fire2 = bool(buttons & IN_ATTACK2)
        fresh_r = bool(buttons & IN_RELOAD) and not (self.prev_buttons & IN_RELOAD)
        key = _vm_key(v_mdl)
        is_knife = key.startswith("v_knife")
        is_gren = key.startswith("v_eq_") and VM_GRENADE_ANIMS

        # 1. a one-shot animation has ended
        if self.vm_attack_end_tick and now >= self.vm_attack_end_tick:
            self.vm_attack_end_tick = 0
            if self.vm_queue:  # next step of the shotgun reload
                seq, secs = self.vm_queue.pop(0)
                self._vm_play("reload", seq, secs)
            elif self.vm_gren == 2:  # thrown: draw the next grenade
                self.vm_gren = 0
                self.vm_action = ""
                self._begin_draw()
                return
            elif self.vm_gren == 1:
                pass  # pin pulled: stay on the last frame until the button is released
            else:
                self._vm_idle()

        # 2. grenades: left click = pull the pin, release = throw
        if is_gren and tbl.get("pullpin") and tbl.get("throw"):
            if self.vm_gren == 0 and fresh1:
                self.vm_dash = 0
                self.vm_gren = 1
                seq, secs, _ = tbl["pullpin"][0]
                self._vm_play("pin", seq, secs)
                return
            if self.vm_gren == 1 and not fire1:
                self.vm_gren = 2
                seq, secs, _ = tbl["throw"][0]
                self._vm_play("throw", seq, secs)
                return
            if self.vm_gren:
                return

        # a shotgun reload can be interrupted by shooting
        if self.vm_action == "reload" and self.vm_queue and fire1:
            self.vm_queue = []
            self.vm_attack_end_tick = 0
            self.vm_action = ""

        # 3. reload (R)
        if VM_RELOAD_ANIMS and fresh_r and self.vm_action != "reload" and not is_knife and not is_gren:
            steps: List[Tuple[int, float]] = []
            if tbl.get("reload_start"):
                shells = max(1, min(self.vm_shots, int(self.weapons[self.active_weapon_idx].get("clip", 8) or 8)))
                steps.append(tbl["reload_start"][0][:2])
                if tbl.get("reload_insert"):
                    steps += [tbl["reload_insert"][0][:2]] * shells
                if tbl.get("reload_finish"):
                    steps.append(tbl["reload_finish"][0][:2])
            elif tbl.get("reload"):
                steps.append(tbl["reload"][0][:2])
            if steps:
                first = steps.pop(0)
                self.vm_queue = steps
                self.vm_dash = 0
                self.vm_shots = 0
                self._vm_play("reload", first[0], first[1])
                return

        # 4. attack: guns shoot, knives slash (left click) and stab (right click)
        if self.vm_action != "reload" and now >= self.vm_next_attack_tick:
            lst = None
            cooldown = 0.0
            kind = ""
            if is_knife:
                if fire1 and tbl.get("primary"):
                    lst, cooldown, kind = tbl["primary"], VM_KNIFE_SLASH_SECONDS, "slash"
                elif fire2 and tbl.get("secondary"):
                    lst, cooldown, kind = tbl["secondary"], VM_KNIFE_STAB_SECONDS, "stab"
            elif not is_gren:
                policy = get_fire_policy(v_mdl)
                if policy is not None and tbl.get("primary"):
                    auto, cooldown = policy
                    if fire1 if auto else fresh1:
                        lst, kind = tbl["primary"], "shoot"
            if lst:
                seq, secs, _ = lst[self.vm_attack_rr % len(lst)]
                self.vm_attack_rr += 1
                self.vm_shots += 1
                self.vm_dash = 0
                self.vm_next_attack_tick = now + self._tick_count(cooldown)
                self._vm_play("attack", seq, secs)
                return

        # 5. dash (Run key, V, while moving on the ground)
        if VM_DASH_ANIMS and tbl.get("dash"):
            speed = math.hypot(self.vel[0], self.vel[1])
            want = bool(buttons & VM_DASH_MASK) and speed > VM_DASH_MIN_SPEED and self.on_ground and not self.ducked
            dash = tbl["dash"][0]
            if want:
                # shooting animations are cut by the dash, reload and throw are not
                free = self.vm_action == "" or (self.vm_action == "attack" and now >= self.vm_next_attack_tick)
                if self.vm_dash in (0, 3) and free:
                    self.vm_action = ""
                    self.vm_attack_end_tick = 0
                    if tbl.get("enter_dash"):
                        self._vm_dash_play(1, tbl["enter_dash"][0])
                    else:
                        self._vm_dash_play(2, dash)
                elif self.vm_dash == 1 and now >= self.vm_dash_end_tick:
                    self._vm_dash_play(2, dash)
                elif self.vm_dash == 2 and self.vm_dash_end_tick and now >= self.vm_dash_end_tick:
                    self._vm_dash_play(2, dash)
            elif self.vm_dash in (1, 2):
                if tbl.get("leave_dash"):
                    self._vm_dash_play(3, tbl["leave_dash"][0])
                else:
                    self.vm_dash = 0
                    self._vm_idle()
            elif self.vm_dash == 3 and now >= self.vm_dash_end_tick:
                self.vm_dash = 0
                if self.vm_action == "":
                    self._vm_idle()

    def _simulate_step(self, cmd: UserCmd, dt: float) -> None:
        want_duck = bool(cmd.buttons & IN_DUCK)
        if want_duck:
            self.ducked = True
        elif self.ducked:
            # Stand up only if 72-unit hull fits
            if self.collider is None or not self.collider.trace_box(
                tuple(self.pos), tuple(self.pos), (-16.0, -16.0, 0.0), (16.0, 16.0, 72.0)
            ).startsolid:
                self.ducked = False

        hull_mins = (-16.0, -16.0, 0.0)
        hull_maxs = (16.0, 16.0, 36.0 if self.ducked else 72.0)
        can_run = bool(cmd.buttons & IN_SPEED) and cmd.forwardmove > 0 and not self.ducked and not (cmd.buttons & IN_SLOWWALK)
        self.running = can_run and (self.running or self.on_ground)
        self.maxspeed = RUN_SPEED if self.running else WALK_SPEED
        max_speed = 85.0 if self.ducked else (130.0 if (cmd.buttons & IN_SLOWWALK) else self.maxspeed)

        # Jump check (fresh jump press or bhop while on ground)
        if self.on_ground and (cmd.buttons & IN_JUMP) and not (self.prev_buttons & IN_JUMP):
            self.on_ground = False
            self.vel[2] = 301.993  # Source CS jump velocity sqrt(2 * 800 * 57)

        # Horizontal wish velocity from yaw, forwardmove, sidemove
        yaw_rad = math.radians(cmd.viewangles[1])
        fwd_x, fwd_y = math.cos(yaw_rad), math.sin(yaw_rad)
        right_x, right_y = math.sin(yaw_rad), -math.cos(yaw_rad)

        fmove = max(-400.0, min(400.0, cmd.forwardmove))
        side_limit = 0.56 * RUN_SPEED if self.running else 400.0
        smove = max(-side_limit, min(side_limit, cmd.sidemove))
        wish_x = fwd_x * fmove + right_x * smove
        wish_y = fwd_y * fmove + right_y * smove
        wish_spd = math.hypot(wish_x, wish_y)
        if wish_spd > 0.001:
            wish_dir_x, wish_dir_y = wish_x / wish_spd, wish_y / wish_spd
            if wish_spd > max_speed:
                wish_spd = max_speed
        else:
            wish_dir_x, wish_dir_y, wish_spd = 0.0, 0.0, 0.0

        if self.on_ground:
            # Ground friction (sv_friction = 4.8, sv_stopspeed = 75)
            spd = math.hypot(self.vel[0], self.vel[1])
            if spd > 0.1:
                ctrl = 75.0 if spd < 75.0 else spd
                drop = ctrl * 4.8 * dt
                new_spd = max(0.0, spd - drop) / spd
                self.vel[0] *= new_spd
                self.vel[1] *= new_spd
            else:
                self.vel[0] = 0.0
                self.vel[1] = 0.0

            # Ground accelerate (sv_accelerate = 5.6)
            cur_spd = self.vel[0] * wish_dir_x + self.vel[1] * wish_dir_y
            add_spd = wish_spd - cur_spd
            if add_spd > 0.0:
                accel_spd = min(add_spd, 5.6 * wish_spd * dt)
                self.vel[0] += accel_spd * wish_dir_x
                self.vel[1] += accel_spd * wish_dir_y
            self.vel[2] = 0.0
        else:
            # Air accelerate (sv_airaccelerate = 10, air_speed_cap = 30)
            wish_cap = min(wish_spd, 30.0)
            cur_spd = self.vel[0] * wish_dir_x + self.vel[1] * wish_dir_y
            add_spd = wish_cap - cur_spd
            if add_spd > 0.0:
                accel_spd = min(add_spd, 10.0 * wish_spd * dt)
                self.vel[0] += accel_spd * wish_dir_x
                self.vel[1] += accel_spd * wish_dir_y
            self.vel[2] -= 800.0 * dt * 0.5

        if self.collider is None:
            self.pos[0] += self.vel[0] * dt
            self.pos[1] += self.vel[1] * dt
            self.pos[2] += self.vel[2] * dt
            self.on_ground = True
            self.vel[2] = 0.0
            return

        # Move with BSP slide + 18-unit step-up on ground
        self._step_slide_move(dt, hull_mins, hull_maxs)

        if not self.on_ground:
            self.vel[2] -= 800.0 * dt * 0.5

        # Ground categorize trace (2 units down)
        if self.vel[2] <= 140.0:
            gtr = self.collider.trace_box(
                (self.pos[0], self.pos[1], self.pos[2]),
                (self.pos[0], self.pos[1], self.pos[2] - 2.0),
                hull_mins,
                hull_maxs,
            )
            if gtr.fraction < 1.0 and gtr.normal[2] >= 0.7 and not gtr.startsolid:
                self.pos[2] = gtr.endpos[2]
                self.on_ground = True
                self.vel[2] = 0.0
            elif gtr.fraction == 1.0:
                self.on_ground = False

    def _slide_move(
        self,
        pos: List[float],
        vel: List[float],
        dt: float,
        mins: Tuple[float, float, float],
        maxs: Tuple[float, float, float],
    ) -> Tuple[List[float], List[float], bool]:
        assert self.collider is not None
        p = list(pos)
        v = list(vel)
        time_left = dt
        blocked_wall = False
        planes: List[Tuple[float, float, float]] = []

        for _ in range(4):
            if time_left <= 0.0:
                break
            end = (p[0] + v[0] * time_left, p[1] + v[1] * time_left, p[2] + v[2] * time_left)
            tr = self.collider.trace_box((p[0], p[1], p[2]), end, mins, maxs)
            if tr.allsolid:
                v = [0.0, 0.0, 0.0]
                break
            if tr.fraction > 0.0:
                p = list(tr.endpos)
            if tr.fraction == 1.0:
                break
            if tr.normal[2] < 0.7:
                blocked_wall = True
            time_left -= time_left * tr.fraction
            planes.append(tr.normal)

            # Clip velocity against hit planes
            for nx, ny, nz in planes:
                backoff = v[0] * nx + v[1] * ny + v[2] * nz
                if backoff < 0.0:
                    v[0] -= nx * backoff
                    v[1] -= ny * backoff
                    v[2] -= nz * backoff
        return p, v, blocked_wall

    def _step_slide_move(
        self,
        dt: float,
        mins: Tuple[float, float, float],
        maxs: Tuple[float, float, float],
    ) -> None:
        assert self.collider is not None
        start_pos = list(self.pos)
        start_vel = list(self.vel)
        down_pos, down_vel, blocked = self._slide_move(start_pos, start_vel, dt, mins, maxs)
        if not blocked or not self.on_ground:
            self.pos, self.vel = down_pos, down_vel
            return

        # Try stepping up 18 units (stairs, curbs, crates)
        step_size = 18.0
        up_tr = self.collider.trace_box(
            tuple(start_pos), (start_pos[0], start_pos[1], start_pos[2] + step_size), mins, maxs
        )
        if up_tr.allsolid:
            self.pos, self.vel = down_pos, down_vel
            return
        up_pos = list(up_tr.endpos)
        step_pos, step_vel, _ = self._slide_move(up_pos, start_vel, dt, mins, maxs)
        drop_tr = self.collider.trace_box(
            tuple(step_pos), (step_pos[0], step_pos[1], step_pos[2] - step_size), mins, maxs
        )
        if not drop_tr.allsolid:
            step_pos = list(drop_tr.endpos)

        dist_down = math.hypot(down_pos[0] - start_pos[0], down_pos[1] - start_pos[1])
        dist_step = math.hypot(step_pos[0] - start_pos[0], step_pos[1] - start_pos[1])
        if dist_step > dist_down and (drop_tr.fraction == 1.0 or drop_tr.normal[2] >= 0.7):
            self.pos, self.vel = step_pos, step_vel
        else:
            self.pos, self.vel = down_pos, down_vel

    def _build_player_props(self) -> Dict[str, Any]:
        w_active_ent = self.active_weapon_ent()
        my_wpns = {
            f"m_hMyWeapons.{i:03d}": (
                make_ehandle(self.ENT_FIRST_WEAPON + i, 1)
                if i < len(self.weapons)
                else INVALID_EHANDLE
            )
            for i in range(6)
        }
        ammo = {f"localdata.m_iAmmo.{i:03d}": 90 for i in range(16)}
        flags = FL_CLIENT | (FL_ONGROUND if self.on_ground else 0) | (FL_DUCKING if self.ducked else 0)
        view_z = 46.0 if self.ducked else 64.0
        ground_eh = make_ehandle(self.ENT_WORLD, 1) if self.on_ground else INVALID_EHANDLE
        hull_max_z = 36.0 if self.ducked else 72.0

        props: Dict[str, Any] = {
            "m_vecOrigin": tuple(self.pos),
            "m_angRotation": (0.0, self.angles[1], 0.0),
            "m_nModelIndex": self.model_indices[self.player_mdl],
            "m_fEffects": 0,
            "m_iTeamNum": 3,  # CT
            "m_hOwnerEntity": INVALID_EHANDLE,
            "moveparent": INVALID_EHANDLE,
            "movetype": MOVETYPE_WALK,
            "m_Collision.m_vecMins": (-16.0, -16.0, 0.0),
            "m_Collision.m_vecMaxs": (16.0, 16.0, hull_max_z),
            "m_Collision.m_nSolidType": 2,  # SOLID_BBOX
            "m_nSequence": 1,
            "m_nSkin": 0,
            "m_nBody": 0,
            "m_flPlaybackRate": 1.0,
            "bcc_localdata.m_flNextAttack": 0.0,
            "m_hActiveWeapon": make_ehandle(w_active_ent, 1),
            "localdata.m_Local.m_iHideHUD": 0,
            "localdata.m_Local.m_bDucked": 1 if self.ducked else 0,
            "localdata.m_Local.m_bDucking": 0,
            "localdata.m_Local.m_flFallVelocity": max(0.0, -self.vel[2]),
            "localdata.m_Local.m_bDrawViewmodel": 1,
            "localdata.m_Local.m_bWearingSuit": 1,
            "localdata.m_Local.m_flStepSize": 18.0,
            "localdata.m_Local.m_bAllowAutoMovement": 1,
            "localdata.m_vecViewOffset[0]": 0.0,
            "localdata.m_vecViewOffset[1]": 0.0,
            "localdata.m_vecViewOffset[2]": view_z,
            "localdata.m_flFriction": 1.0,
            "localdata.m_nTickBase": self.tick_base,
            "localdata.m_hLastWeapon": INVALID_EHANDLE,
            "localdata.m_hGroundEntity": ground_eh,
            "localdata.m_vecVelocity[0]": self.vel[0],
            "localdata.m_vecVelocity[1]": self.vel[1],
            "localdata.m_vecVelocity[2]": self.vel[2],
            "localdata.m_flLaggedMovementValue": 1.0,
            "pl.deadflag": 0,
            "m_iFOV": 0,
            "m_iDefaultFOV": 90,
            "m_iHealth": 100,
            "m_lifeState": 0,  # LIFE_ALIVE
            "m_flMaxspeed": self.maxspeed,
            "m_fFlags": flags,
            "m_iObserverMode": 0,
            "m_hObserverTarget": INVALID_EHANDLE,
            "m_hViewModel": [make_ehandle(self.ENT_VIEWMODEL, 1), INVALID_EHANDLE],
            "cslocaldata.m_flStamina": 0.0,
            "cslocaldata.m_flVelocityModifier": 1.0,
            "cslocaldata.m_vecOrigin": tuple(self.pos),
            "cslocaldata.m_bCanPlayerRun": 1,
            "cslocaldata.m_bCanPlayerJump": 1,
            "cslocaldata.game_character.m_iSex": self.gender,
            "cslocaldata.game_character.m_iCharacter": self.char_type,
            "cslocaldata.m_Energy.m_nEnergyAmount": 1000,  # client needs >= 500 to start running
            "m_iPlayerState": 0,  # STATE_ACTIVE
            "m_iAccount": 16000,
            "m_iClass": 1,
            "m_ArmorValue": 100,
            "m_angEyeAngles[0]": self.angles[0],
            "m_angEyeAngles[1]": self.angles[1],
            "m_bHasHelmet": 1,
            "m_iMaxHealth": 100,
        }
        props.update(my_wpns)
        props.update(ammo)
        return props

    def _build_viewmodel_props(self) -> Dict[str, Any]:
        w = self.weapons[self.active_weapon_idx]
        return {
            "m_nModelIndex": self.model_indices[w["v_mdl"]],
            "m_nSkin": w["skin"],
            "m_nBody": 0,
            "m_nSequence": self.vm_seq,
            "m_nViewModelIndex": 0,
            "m_flPlaybackRate": 1.0,
            "m_fEffects": 0,
            "m_nAnimationParity": self.vm_parity,
            "m_hWeapon": make_ehandle(self.active_weapon_ent(), 1),
            "m_hOwner": make_ehandle(self.ENT_PLAYER, 1),
        }

    def _build_weapon_props(self, idx: int) -> Dict[str, Any]:
        w = self.weapons[idx]
        player_eh = make_ehandle(self.ENT_PLAYER, 1)
        v_idx = self.model_indices[w["v_mdl"]]
        w_idx = self.model_indices[w["w_mdl"]]
        is_active = idx == self.active_weapon_idx
        props: Dict[str, Any] = {
            "m_nModelIndex": w_idx,
            "m_fEffects": 0 if is_active else 32,  # EF_NODRAW when holstered
            "m_hOwnerEntity": player_eh,
            "moveparent": player_eh,
            "m_nSkin": w["skin"],
            "m_flPlaybackRate": 1.0,
            "LocalWeaponData.m_iClip1": w["clip"],
            "LocalWeaponData.m_iClip2": -1,
            "LocalWeaponData.m_iPrimaryAmmoType": w["ammo_type"],
            "LocalWeaponData.m_iSecondaryAmmoType": -1,
            "LocalWeaponData.m_nViewModelIndex": 0,
            "LocalActiveWeaponData.m_flNextPrimaryAttack": 0.0,
            "LocalActiveWeaponData.m_flNextSecondaryAttack": 0.0,
            "LocalActiveWeaponData.m_flTimeWeaponIdle": 0.0,
            "m_iViewModelIndex": v_idx,
            "m_iWorldModelIndex": w_idx,
            "m_iState": 2 if is_active else 1,  # WEAPON_IS_ACTIVE / WEAPON_IS_CARRIED_BY_PLAYER
            "m_hOwner": player_eh,
        }
        if int(w.get("idx", 0)) > 0:
            props["sting_weaponinfo.m_iStingItemIndex"] = int(w["idx"])
        return props

    def build_full_snapshot(self, bw_cls) -> Tuple[int, Any]:
        """Build full non-delta SVC_PacketEntities data BitWriter for all initial entities."""
        ebw = bw_cls()
        wmins = self.collider.world_mins if self.collider else (-8192.0, -8192.0, -4096.0)
        wmaxs = self.collider.world_maxs if self.collider else (8192.0, 8192.0, 4096.0)

        entities: List[Tuple[int, str, str, Dict[str, Any]]] = [
            (
                self.ENT_WORLD,
                "CWorld",
                "DT_World",
                {
                    "m_nModelIndex": 1,  # maps/<map>.bsp
                    "m_WorldMins": wmins,
                    "m_WorldMaxs": wmaxs,
                },
            ),
            (
                self.ENT_PLAYER,
                "CCSPlayer",
                "DT_CSPlayer",
                self._build_player_props(),
            ),
            (
                self.ENT_VIEWMODEL,
                "CPredictedViewModel",
                "DT_PredictedViewModel",
                self._build_viewmodel_props(),
            ),
            (
                self.ENT_GAMERULES,
                "CCSGameRulesProxy",
                "DT_CSGameRulesProxy",
                {
                    "cs_gamerules_data.m_bFreezePeriod": 0,
                    "cs_gamerules_data.m_iRoundTime": 600,
                    "cs_gamerules_data.m_fRoundStartTime": 0.0,
                    "cs_gamerules_data.m_flGameStartTime": 0.0,
                    "cs_gamerules_data.m_iNumCTWins": 0,
                    "cs_gamerules_data.m_iNumTerroristWins": 0,
                    "cs_gamerules_data.m_iMaxGoals": 100,
                    "cs_gamerules_data.m_GameModeID": 0,
                    "cs_gamerules_data.m_bSkillEnabled": 1,
                    "cs_gamerules_data.m_iRoundWinStatus": 0,
                },
            ),
            (
                self.ENT_TEAM_T,
                "CCSTeam",
                "DT_CSTeam",
                {
                    "m_iTeamNum": 2,
                    "m_iScore": 0,
                    "m_iRoundsWon": 0,
                    "m_szTeamname": "TERRORIST",
                },
            ),
            (
                self.ENT_TEAM_CT,
                "CCSTeam",
                "DT_CSTeam",
                {
                    "m_iTeamNum": 3,
                    "m_iScore": 0,
                    "m_iRoundsWon": 0,
                    "m_szTeamname": "CT",
                },
            ),
            (
                self.ENT_PLAYER_RESOURCE,
                "CCSPlayerResource",
                "DT_CSPlayerResource",
                {
                    "m_iPing.001": 5,
                    "m_iScore.001": 0,
                    "m_iDeaths.001": 0,
                    "m_bConnected.001": 1,
                    "m_iTeam.001": 3,
                    "m_bAlive.001": 1,
                    "m_iHealth.001": 100,
                },
            ),
        ]

        for idx, w in enumerate(self.weapons):
            entities.append((self.ENT_FIRST_WEAPON + idx, w["class"], w["dt"], self._build_weapon_props(idx)))

        entities.sort(key=lambda x: x[0])
        header_base = -1
        for ent_id, cname, dt_name, props in entities:
            delta_m1 = ent_id - header_base - 1
            header_base = ent_id
            write_ubit_var(ebw, delta_m1)
            ebw.write_bit(0)  # !LeavePVS
            ebw.write_bit(1)  # EnterPVS
            ebw.write_ubitlong(self.schema.class_id_of(cname), self.schema.class_bits)
            ebw.write_ubitlong(1, 10)  # serial = 1 (NUM_SERIAL_NUM_BITS = 10)
            self.schema.encode_entity_fields(ebw, dt_name, props)

        return len(entities), ebw

    def build_delta_update(self, bw_cls) -> Tuple[int, Any]:
        """Per-tick delta: CCSPlayer + CPredictedViewModel (+ weapons when the active weapon changed)."""
        ebw = bw_cls()
        header_base = -1
        count = 0

        def header(ent_id: int) -> None:
            nonlocal header_base, count
            write_ubit_var(ebw, ent_id - header_base - 1)
            header_base = ent_id
            count += 1
            ebw.write_bit(0)  # !LeavePVS
            ebw.write_bit(0)  # delta (already in PVS)

        w_active_ent = self.active_weapon_ent()
        w = self.weapons[self.active_weapon_idx]
        flags = FL_CLIENT | (FL_ONGROUND if self.on_ground else 0) | (FL_DUCKING if self.ducked else 0)
        view_z = 46.0 if self.ducked else 64.0
        ground_eh = make_ehandle(self.ENT_WORLD, 1) if self.on_ground else INVALID_EHANDLE

        header(self.ENT_PLAYER)
        self.schema.encode_entity_fields(
            ebw,
            "DT_CSPlayer",
            {
                "m_vecOrigin": tuple(self.pos),
                "m_angRotation": (0.0, self.angles[1], 0.0),
                "m_hActiveWeapon": make_ehandle(w_active_ent, 1),
                "localdata.m_Local.m_bDucked": 1 if self.ducked else 0,
                "localdata.m_Local.m_flFallVelocity": max(0.0, -self.vel[2]),
                "localdata.m_vecViewOffset[2]": view_z,
                "localdata.m_nTickBase": self.tick_base,
                "localdata.m_hGroundEntity": ground_eh,
                "localdata.m_vecVelocity[0]": self.vel[0],
                "localdata.m_vecVelocity[1]": self.vel[1],
                "localdata.m_vecVelocity[2]": self.vel[2],
                "m_fFlags": flags,
                "m_flMaxspeed": self.maxspeed,
                "cslocaldata.m_vecOrigin": tuple(self.pos),
                "m_angEyeAngles[0]": self.angles[0],
                "m_angEyeAngles[1]": self.angles[1],
                **(
                    {"localdata.m_hLastWeapon": make_ehandle(self.last_weapon_ent, 1)}
                    if self.last_weapon_ent is not None
                    else {}
                ),
            },
        )

        header(self.ENT_VIEWMODEL)
        self.schema.encode_entity_fields(
            ebw,
            "DT_PredictedViewModel",
            {
                "m_nModelIndex": self.model_indices[w["v_mdl"]],
                "m_nSkin": w["skin"],
                "m_nSequence": self.vm_seq,
                "m_nAnimationParity": self.vm_parity,
                "m_hWeapon": make_ehandle(w_active_ent, 1),
            },
        )

        if self.weapons_dirty:
            self.weapons_dirty = False
            for idx, wi in enumerate(self.weapons):
                header(self.ENT_FIRST_WEAPON + idx)
                vals: Dict[str, Any] = {
                    "m_fEffects": 0 if idx == self.active_weapon_idx else 32,
                    "m_iState": 2 if idx == self.active_weapon_idx else 1,
                }
                if VM_ANIM_BLOCK_FIRE and idx == self.active_weapon_idx and self.vm_draw_end_tick:
                    ready = self.vm_draw_end_tick * self.TICK_INTERVAL  # curtime when draw ends
                    vals["LocalActiveWeaponData.m_flNextPrimaryAttack"] = ready
                    vals["LocalActiveWeaponData.m_flNextSecondaryAttack"] = ready
                    vals["LocalActiveWeaponData.m_flTimeWeaponIdle"] = ready
                self.schema.encode_entity_fields(ebw, wi["dt"], vals)
        return count, ebw
