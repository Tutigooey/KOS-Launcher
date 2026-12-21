"""Pinapatakbo ang gameserver.py (UDP match server) gamit ang mapa ng room na pinili sa lobby.

Ilagay sa tabi ng .csproj, kasama ng gameserver.py, tapos: python run_match.py
Ang IP at port ay kinukuha mula sa GameServer.cs (MatchIp / MatchPort) para laging magkapareho.
"""
import asyncio
import re
from pathlib import Path

import gameserver

HERE = Path(__file__).resolve().parent

# Ginagamit lang kung hindi mabasa ang GameServer.cs
DEFAULT_HOST = "127.0.0.2"
DEFAULT_PORT = 27115

# PANSAMANTALA para sa pagsubok: laging ito ang mapang ipapadala sa client, anuman ang pinili sa room.
# Ito lang ang mapang may kilalang CRC sa gameserver.py (MAP_CRCS). Gawing None para sundin ang mapa ng room
# (kailangan munang may CRC ang mapa sa MAP_CRCS).
FORCE_MAP = None


def match_address() -> tuple[str, int]:
    cs = HERE / "GameServer.cs"
    text = cs.read_text(encoding="utf-8-sig") if cs.exists() else ""
    ip = re.search(r'const string MatchIp = "([^"]+)"', text)
    port = re.search(r"const int MatchPort = (\d+)", text)
    return (ip.group(1) if ip else DEFAULT_HOST, int(port.group(1)) if port else DEFAULT_PORT)


def find_map_files() -> list[Path]:
    """Hinahanap ang current_map.txt sa folder ng script at sa mga subfolder (bin/Debug...), kasi baka
    ibang folder ang pinagsusulatan ng GameServer.cs."""
    found = {}
    direct = HERE / "current_map.txt"
    if direct.exists():
        found[direct] = direct.stat().st_mtime
    for p in HERE.rglob("current_map.txt"):
        found[p] = p.stat().st_mtime
    for p in HERE.parent.glob("current_map.txt"):
        found[p] = p.stat().st_mtime
    return sorted(found, key=found.get, reverse=True)


def current_map() -> str:
    if FORCE_MAP:
        print(f"[match] FORCE_MAP: {FORCE_MAP}")
        return FORCE_MAP
    # isinusulat ng GameServer.cs kapag pinindot ang Start; kunin ang pinakabago
    files = find_map_files()
    if not files:
        print(f"[match] BABALA: walang current_map.txt na nahanap sa {HERE}. Gagamitin ang tdm_practice.")
        return "tdm_practice"
    f = files[0]
    name = f.read_text(encoding="utf-8-sig").strip()
    if not name:
        print(f"[match] BABALA: walang laman ang {f} (walang mapang napili sa room). Gagamitin ang tdm_practice.")
        return "tdm_practice"
    print(f"[match] mapa: {name}  (galing sa {f})")
    return name


async def main() -> None:
    host, port = match_address()
    try:
        transport = await gameserver.start_udp_server(host, port, map_getter=current_map)
    except OSError as e:
        print(f"[match] HINDI makuha ang udp://{host}:{port} -> {e}")
        print("[match] Posibleng may ibang gumagamit ng port (ibang python.exe, ks.exe)")
        print(f"[match] o nasa excluded range ito. Subukan: netstat -ano -p UDP | findstr {port}")
        print("[match] at: netsh int ipv4 show excludedportrange protocol=udp")
        return

    print(f"[match] UDP server sa {host}:{port} (Ctrl+C para ihinto)")
    try:
        await asyncio.Future()
    finally:
        transport.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[match] tumigil na")
