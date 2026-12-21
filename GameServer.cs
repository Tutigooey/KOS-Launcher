using System.Globalization;
using System.Net.WebSockets;
using System.Text;
using System.Text.RegularExpressions;

// Isang packet = listahan ng (key, value). Ang Packet na value ay nagiging sub-key.
sealed class Packet : List<KeyValuePair<string, object>>
{
    public void Add(string key, object value) => Add(new KeyValuePair<string, object>(key, value));
}

sealed class Client
{
    public Client(WebSocket ws) { Ws = ws; }
    public WebSocket Ws { get; }
    public SemaphoreSlim SendLock { get; } = new(1, 1);
    public string? Name { get; set; }        // pangalang ipinapakita (nasa lobby kapag hindi null)
    public string? Account { get; set; }     // account name mula sa login (nMsg 31)
    public bool Ready { get; set; }          // naka-Ready sa loob ng room
}

sealed class Room
{
    public int Id;
    public string Name = "Room", Map = "", Password = "", Master = "Player";
    public int Weapon, Max = 16, Mode, Rounds = 5, Crones, Random, Skill = 1, Bhop, AiLevel, MaxBots;
    public int TdmGoals = 100, FfaGoals = 30, SnwGoals = 30, TdmTime = 10, FfaTime = 10, SnwTime = 10;
    // Mode 3 = FFA, 5 = Snowball; ang iba ay gumagamit ng TDM na goal at oras
    public int Kills => Mode == 3 ? FfaGoals : Mode == 5 ? SnwGoals : TdmGoals;
    public int Time => Mode == 3 ? FfaTime : Mode == 5 ? SnwTime : TdmTime;
    public List<Client> Members = new();
}

static class GameServer
{
    // Kailangang tumugma sa port na pinapakinggan ng server na ito
    const string ChannelAddress = "ws://127.0.0.1:27015";

    // ---------------- Estado ----------------
    static readonly List<Client> Players = new();                       // mga nasa lobby
    static readonly SortedDictionary<int, Room> Rooms = new();          // room id -> room
    static readonly HashSet<string> TakenNames = new(StringComparer.OrdinalIgnoreCase);
    static int nextRoomId = 1;
    static readonly SemaphoreSlim Gate = new(1, 1);                     // isang handler lang sa isang oras

    // ---------------- Accounts (naka-save sa accounts.json) ----------------
    const int StartCrones = 99999, StartPoints = 99999;

    sealed class Item
    {
        public int id { get; set; }
        public string category { get; set; } = "";
        public string name { get; set; } = "";
        public int type { get; set; }
        public int equipped { get; set; }
        [System.Text.Json.Serialization.JsonPropertyName("sealed")]
        public int Sealed { get; set; }
        public int @default { get; set; }
        public int slot { get; set; }
        public int kills { get; set; } = -1;
        public string expiry { get; set; } = "";
        public string remaining { get; set; } = "";
    }

    sealed class Account
    {
        public string strDisplayName { get; set; } = "";
        public int? slot_type { get; set; }          // card na pinili sa Create Character (0..11)
        public int char_type { get; set; }
        public int crones { get; set; } = StartCrones;
        public int points { get; set; } = StartPoints;
        public List<Item> inventory { get; set; } = new();
        public int Type => slot_type ?? char_type;
    }

    // Folder ng proyekto (kung saan nakalagay ang shop_catalog_2023.json at ang mga .py). Dito isinusulat ang
    // accounts.json at current_map.txt para madaling mabasa ng run_match.py at gameserver.py.
    static readonly string SharedDir = FindSharedDir();

    static string FindSharedDir()
    {
        for (var dir = new DirectoryInfo(AppContext.BaseDirectory); dir != null; dir = dir.Parent)
            if (File.Exists(Path.Combine(dir.FullName, "shop_catalog_2023.json"))) return dir.FullName;
        return AppContext.BaseDirectory;
    }

    static readonly string AccountsPath = Path.Combine(SharedDir, "accounts.json");
    static readonly Dictionary<string, Account> Accounts = LoadAccounts();

    static Dictionary<string, Account> LoadAccounts()
    {
        // Lumang lokasyon (folder ng exe): kopyahin kung wala pa sa folder ng proyekto
        string oldPath = Path.Combine(AppContext.BaseDirectory, "accounts.json");
        if (!File.Exists(AccountsPath) && File.Exists(oldPath) && oldPath != AccountsPath)
            File.Copy(oldPath, AccountsPath);

        // Kapag sira ang file, hihinto ang server sa halip na patungan ang laman nito.
        var loaded = File.Exists(AccountsPath)
            ? System.Text.Json.JsonSerializer.Deserialize<Dictionary<string, Account>>(File.ReadAllText(AccountsPath))
            : null;
        var result = loaded ?? new Dictionary<string, Account>();
        foreach (var a in result.Values) TakenNames.Add(a.strDisplayName);
        return result;
    }

    static void SaveAccounts()
    {
        string temp = AccountsPath + ".tmp";
        File.WriteAllText(temp, System.Text.Json.JsonSerializer.Serialize(Accounts,
            new System.Text.Json.JsonSerializerOptions { WriteIndented = true }));
        File.Move(temp, AccountsPath, true);
    }

    static Account? AccountOf(Client c) =>
        c.Account != null && Accounts.TryGetValue(c.Account, out var a) ? a : null;

    // ---------------- KeyValues ----------------
    static readonly Regex KvLine = new(@"^\s*""([^""]*)""[ \t]+""(.*)""\s*$", RegexOptions.Multiline);

    static Dictionary<string, string> ParseKeyValues(string text)
    {
        var result = new Dictionary<string, string>();
        foreach (Match m in KvLine.Matches(text))
            result[m.Groups[1].Value] = m.Groups[2].Value;
        return result;
    }

    static string FormatValue(object? v) => v switch
    {
        null => "",
        double d => FormatDouble(d),
        float f => FormatDouble(f),
        _ => Convert.ToString(v, CultureInfo.InvariantCulture) ?? "",
    };

    static string FormatDouble(double d) =>
        d == Math.Floor(d) ? d.ToString("0.0", CultureInfo.InvariantCulture)
                           : d.ToString(CultureInfo.InvariantCulture);

    static string Kv(string name, Packet data, int depth = 0)
    {
        string tab = new string('\t', depth);
        var sb = new StringBuilder();
        sb.Append($"{tab}\"{name}\"\n{tab}{{\n");
        foreach (var (key, value) in data)
        {
            if (value is Packet sub)
                sb.Append(Kv(key, sub, depth + 1));
            else
            {
                string text = FormatValue(value).Replace('"', '\'');
                sb.Append($"{tab}\t\"{key}\"\t\t\"{text}\"\n");
            }
        }
        sb.Append($"{tab}}}\n");
        return sb.ToString();
    }

    static string Get(Dictionary<string, string> f, string key, string def = "") =>
        f.TryGetValue(key, out var v) ? v : def;

    static int Num(Dictionary<string, string> f, string key, int def = 0) =>
        f.TryGetValue(key, out var v)
        && double.TryParse(v, NumberStyles.Float, CultureInfo.InvariantCulture, out var d)
            ? (int)Math.Clamp(d, int.MinValue, int.MaxValue)
            : def;

    // ---------------- Pagpapadala ----------------
    static async Task SendAsync(Client c, Packet data)
    {
        string packet = Kv("LobbyPacket", data) + "\0";
        Console.WriteLine("  Ipinapadala:\n " + packet);
        byte[] payload = Encoding.ASCII.GetBytes(Convert.ToBase64String(Encoding.UTF8.GetBytes(packet)));

        await c.SendLock.WaitAsync();
        try
        {
            if (c.Ws.State == WebSocketState.Open)
                await c.Ws.SendAsync(new ArraySegment<byte>(payload), WebSocketMessageType.Text, true, CancellationToken.None);
        }
        catch (Exception e) when (e is WebSocketException or ObjectDisposedException or InvalidOperationException)
        {
            // nawala na ang koneksyon
        }
        finally
        {
            c.SendLock.Release();
        }
    }

    // Ang 12 card sa Create Character ay may index 0..11 (kaliwa pakanan, taas pababa).
    // Ang mga talaang ito ay kinuha mula sa preview code ng interface.dll (cl_3dmodel_* commands).
    // 0..5 = unang row (lalaki), 6..8 = lalaki rin sa ikalawang row, 9 = Helen, 10 = Lily, 11 = Via (babae)
    //                                    Vym 707 MPA GB  SAT MPS BR  SS  CA  f9  f10 f11
    static readonly int[] NationByType = { 1, 2, 3, 4, 5, 6, 0, 0, 0, 4, 0, 6 };   // index ng watawat (nNation)
    static readonly int[] FaceByType = { 2, 0, 1, 3, 4, 5, 13, 11, 12, 1, 6, 5 };   // face_id (mukha ng ulo)
    static readonly int[] HairByType = { 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 13, 11 };   // hair_id
    static int At(int[] table, int type) => table[Math.Clamp(type, 0, table.Length - 1)];

    // 9, 10, 11 = babae (ang head model ay w_head kapag nGender == 2)
    static int GenderOf(int characterType) => characterType >= 9 ? 2 : 1;

    // ---------------- Mga sagot: login at channel ----------------
    static Packet LoginReply() => new()
    {
        // nMsg 100: nResult 0=out of date, 2=maling password, 3=custom (nReason),
        // 4=session timeout, 5=banned, 1 = success
        { "nMsg", 100 },
        { "nResult", 1 },
        { "chKey", "LOCALKEY123" },
        { "nAccessLevel", 0 },
        { "Lobby", new Packet
            {
                { "1", new Packet
                    {
                        { "name", "Local Channel" },
                        { "address", ChannelAddress },
                        { "players", 0 },
                        { "maxplayers", 100 },
                        { "state", 1 },          // 0=closed 1=open 2=full 3=busy
                    }
                },
            }
        },
    };

    static Packet ChannelReply(Account acc) => ChannelReply(acc.strDisplayName, acc.Type, acc.crones, acc.points);

    static Packet ChannelReply(string displayName, int charType, int crones, int points) => new()
    {
        // nMsg 31: sagot pagkatapos pumili ng channel (player profile)
        { "nMsg", 31 },
        { "nResult", 1 },
        { "strDisplayName", displayName },
        { "nCharacterType", charType },
        { "nFaceID", At(FaceByType, charType) },
        { "nHairID", At(HairByType, charType) },
        { "nCrones", crones },
        { "nPoints", points },
        { "nNation", At(NationByType, charType) },
        { "nGender", GenderOf(charType) },
        { "nSecretDocs", 0 },
        { "nExpPercentage", 0 },
        { "nKD", 1.0 },
        { "nClass", 0 },
        { "nRank", 1 },
        { "nClanStatus", 0 },
        { "chClanName", "" },
        { "nBattlePass", 0 },
    };

    // ---------------- Rooms ----------------
    // may parameter na ang msg para magamit din sa nMsg 71
    static Packet RoomList(int msg = 59)
    {
        var data = new Packet { { "nMsg", msg }, { "nC", Rooms.Count } };
        int i = 0;
        foreach (var room in Rooms.Values)
        {
            // A=id B=pangalan C=weapon D=mode E=mapa F=players G=max H=status
            // I=master J=kills K=oras L=rounds M=random N=skill O=crones P=may password
            object[] values =
            {
                room.Id, room.Name, room.Weapon, room.Mode, room.Map,
                room.Members.Count, room.Max, 0, room.Master, room.Kills,
                room.Time, room.Rounds, room.Random, room.Skill,
                room.Crones, room.Password.Length > 0 ? 1 : 0, "", 0, 0,
            };
            for (int k = 0; k < values.Length; k++)
                data.Add($"{(char)('A' + k)}{i}", values[k]);
            i++;
        }
        return data;
    }

    static Packet RoomState(Room room, int msg)
    {
        var data = new Packet
        {
            { "nMsg", msg }, { "nResult", 1 },
            { "nRPN", room.Max },               // bilang ng slots
            { "nRID", room.Id }, { "nRMP", room.Max }, { "nGM", room.Mode },
            { "nRS", 0 }, { "nRT", room.Time }, { "nKillGoals", room.Kills },
            { "sMN", room.Map }, { "sRN", room.Name }, { "sRM", room.Master },
            { "nWL", room.Weapon }, { "nEXPRounds", room.Rounds }, { "PMCrones", room.Crones },
            { "RandomTeam", room.Random }, { "Skill", room.Skill }, { "BunnyHop", room.Bhop },
            { "bHP", room.Password.Length > 0 ? 1 : 0 }, { "nMBR", room.MaxBots }, { "AILevel", room.AiLevel },
            { "nTDMGoals", room.Kills },
        };
        var names = room.Members.Select(m => m.Name ?? "Player").ToList();
        // Salitan ang Team 1 at Team 2; ang slot number ng bawat team ay nagsisimula sa 0
        for (int i = 0; i < room.Max; i++)
        {
            data.Add($"nTm{i}", i % 2 + 1);
            data.Add($"nBlkNo{i}", i / 2);
            if (i < names.Count)
            {
                string name = names[i];
                data.Add($"nR{i}", 1);
                data.Add($"sPN{i}", name);
                data.Add($"nRdy{i}", room.Members[i].Ready ? 1 : 0);
                data.Add($"nRk{i}", 1);
                data.Add($"nLv{i}", 1);
                data.Add($"nRM{i}", name == room.Master ? 1 : 0);
                data.Add($"nInG{i}", 0);
                data.Add($"chAvatar{i}", "");
                data.Add($"sCLN{i}", "");
            }
            else
            {
                data.Add($"nR{i}", 0);          // bakanteng slot
            }
        }
        return data;
    }

    static async Task LeaveRooms(Client c)
    {
        foreach (var room in Rooms.Values.ToList())
        {
            if (!room.Members.Remove(c)) continue;
            c.Ready = false;
            if (room.Members.Count == 0)
            {
                Rooms.Remove(room.Id);
                continue;
            }
            string name = c.Name ?? "Player";
            if (room.Master == name)
                room.Master = room.Members[0].Name ?? "Player";
            foreach (var member in room.Members.ToList())
                await SendAsync(member, RoomState(room, 88));
        }
    }

    // ---------------- Ready at Start ----------------
    // Address ng match server (gameserver.py, UDP). Iba ito sa TCP port ng lobby kahit parehong 27015.
    const string MatchIp = "127.0.0.2";
    const int MatchPort = 27115;

    // nMsg 65: nResult 1 = ok (0 = kulang ang players, 2 = nagsimula na, 3 = walang required na weapon)
    static Packet ReadyState(Room room, Client who, bool ready) => new()
    {
        { "nMsg", 65 }, { "nResult", 1 }, { "nReady", ready ? 1 : 0 },
        { "strPlayerName", who.Name ?? "Player" }, { "nInGame", 0 },
        { "nCanGameStart", room.Members.All(m => m.Ready || (m.Name ?? "Player") == room.Master) ? 1 : 0 },
    };

    static async Task OnReady(Client c, Dictionary<string, string> f)
    {
        var room = Rooms.Values.FirstOrDefault(r => r.Members.Contains(c));
        if (room == null) return;

        bool isMaster = room.Master == (c.Name ?? "Player");
        bool allReady = room.Members.All(m => m == c || m.Ready);

        // Hindi master: Ready / Cancel lang. Master na may hindi pa ready: walang magsisimula.
        if (!isMaster || !allReady)
        {
            if (!isMaster) c.Ready = !c.Ready;
            foreach (var member in room.Members.ToList())
                await SendAsync(member, ReadyState(room, c, c.Ready));
            return;
        }

        // Binabasa ito ng run_match.py para malaman ang mapa
        File.WriteAllText(Path.Combine(SharedDir, "current_map.txt"), room.Map);
        Console.WriteLine($"  [start] room={room.Id} map={room.Map}");

        var readyList = new Packet();
        for (int i = 0; i < room.Members.Count; i++)
            readyList.Add($"{i}", new Packet { { "name", room.Members[i].Name ?? "Player" } });

        foreach (var member in room.Members.ToList())
        {
            await SendAsync(member, ReadyState(room, c, true));
            await SendAsync(member, new Packet { { "nMsg", 55 }, { "readyList", readyList }, { "nEnterGame", 1 } });
            // ang client ang magpapatakbo ng "connect <ip>:<port>"
            await SendAsync(member, new Packet { { "nMsg", 57 }, { "strGameServerIP", MatchIp }, { "nPort", MatchPort } });
        }
    }

    // ---------------- Mga handler ----------------
    static async Task OnLogin(Client c, Dictionary<string, string> f) =>
        await SendAsync(c, LoginReply());

    static async Task OnChannel(Client c, Dictionary<string, string> f)
    {
        c.Account = Get(f, "chAccountName", "Player");
        var acc = AccountOf(c);
        if (acc == null)
        {
            // Wala pang character: nResult 5 = ipakita ang Create Character
            // (HULA, galing sa pagbasa ng interface.dll). Kung walang nangyari, palitan ng 1.
            await SendAsync(c, new Packet { { "nMsg", 31 }, { "nResult", 5 } });
            return;
        }
        c.Name = acc.strDisplayName;
        if (!Players.Contains(c)) Players.Add(c);
        await SendAsync(c, ChannelReply(acc));
    }

    static async Task OnKeepAlive(Client c, Dictionary<string, string> f) =>
        await SendAsync(c, new Packet { { "nMsg", 23 } });

    static async Task OnRoomList(Client c, Dictionary<string, string> f) =>
        await SendAsync(c, RoomList(59));

    // ---- Create Room (ginaya sa server.py) ----
    static readonly (int Id, string Name)[] RoomModes =
    {
        (0, "Team Death Match (TDM)"),
        (1, "Explosion Mission (EXP)"),
        (2, "Zombie (ZM)"),
        (3, "Free For All (FFA)"),
        (5, "Snowball Fight (SNW)"),
    };

    static readonly (int Mode, string[] Maps)[] RoomMaps =
    {
        (0, new[] { "tdm_hammer", "tdm_subway", "tdm_subway1", "tdm_oldbrick", "tdm_oldbrick_original", "tdm_oldbrick2", "tdm_oldbrick_fix", "tdm_dustoriginal", "tdm_re_dustoriginal", "tdm_dustoriginal_fix", "tdm_hommage-warehouse", "tdm_re_hommage-warehouse", "tdm_hommage-dust2", "tdm_city", "tdm_aztec", "tdm_aztec_fix", "tdm_gunsmoke", "tdm_shock", "tdm_shibuya", "tdm_taipei_newyork", "tdm_survival_camp", "tdm_infowar", "tdm_the_sniper", "tdm_icetrike", "tdm_allah", "tdm_allah_light", "tdm_jump", "tdm_practice", "tdm_practice1", "tdm_practice_2", "shibuya", "mrt", "infinity", "hiddeneye", "intramuros", "submarine", "beta_test_mall", "death_plant", "tdm_hammer_light", "tdm_oldbrick_light", "tdm_gunsmoke_light", "tdm_shock_light", "tdm_shibuya_light", "tdm_subway_light", "tdm_taipei_newyork_light", "mer_libre", "mer_oldbrick", "mer_shock", "occ_cave", "occ_freedom" }),
        (1, new[] { "exp_firecage", "exp_frontier", "exp_frontier_fix", "exp_hommage-dust2", "exp_hommage-dust2_fix", "exp_district", "exp_eradicate", "exp_frigiliana", "exp_missile", "death_plant", "hiddeneye", "tdm_dustoriginal", "tdm_aztec", "tdm_shibuya", "beta_test_mall" }),
        (2, new[] { "death_plant", "hiddeneye", "infinity", "intramuros", "mrt", "shibuya", "submarine", "tdm_hammer", "tdm_subway", "tdm_subway1", "tdm_oldbrick", "tdm_oldbrick_original", "tdm_oldbrick2", "tdm_dustoriginal", "tdm_hommage-warehouse", "tdm_hommage-dust2", "tdm_shock", "tdm_taipei_newyork", "tdm_gunsmoke", "tdm_aztec", "tdm_survival_camp", "tdm_practice", "exp_firecage", "exp_frontier", "exp_district", "exp_eradicate", "exp_frigiliana" }),
        (3, new[] { "tdm_hammer", "tdm_subway", "tdm_oldbrick", "tdm_oldbrick_original", "tdm_oldbrick2", "tdm_dustoriginal", "tdm_re_dustoriginal", "tdm_hommage-warehouse", "tdm_re_hommage-warehouse", "tdm_hommage-dust2", "tdm_city", "tdm_aztec", "tdm_gunsmoke", "tdm_shock", "tdm_shibuya", "tdm_taipei_newyork", "tdm_survival_camp", "tdm_infowar", "tdm_icetrike", "tdm_allah", "tdm_practice", "tdm_practice_2", "infinity", "shibuya", "mrt", "intramuros", "hiddeneye", "death_plant" }),
        (5, new[] { "tdm_icetrike", "tdm_hammer", "tdm_subway", "tdm_oldbrick", "tdm_oldbrick_original", "tdm_dustoriginal", "tdm_re_dustoriginal", "tdm_hommage-warehouse", "tdm_hommage-dust2", "tdm_city", "tdm_aztec", "tdm_gunsmoke", "tdm_shock", "tdm_shibuya", "tdm_taipei_newyork", "tdm_survival_camp", "tdm_practice", "tdm_practice_2" })
    };

    // nMsg 71 = laman ng Create Room window. Kapag nUpdateRoomMode != 0, kasama ang kasalukuyang settings (c_*).
    static Packet CreateRoomDetails(Room? room)
    {
        var data = new Packet { { "nMsg", 71 }, { "nTotGM", RoomModes.Length } };

        void Options(string total, string prefix, params int[] values)
        {
            if (total.Length > 0) data.Add(total, values.Length);
            for (int i = 0; i < values.Length; i++) data.Add($"{prefix}{i}", values[i]);
        }

        string[] limits = { "All Weapons", "Sniper Only", "Knife Only" };
        data.Add("nTotWR", limits.Length);
        for (int i = 0; i < limits.Length; i++)
        {
            data.Add($"iWR{i}", i);
            data.Add($"nWR{i}", limits[i]);
            data.Add($"iWRB{i}", 0);
        }

        Options("nTotRO", "nRO", 1, 3, 4, 5, 7, 10);
        Options("nTotGK", "nGK", 30, 50, 100, 150, 0);
        Options("nTotTL", "nTL", 10, 5, 15, 20, 0);
        Options("nTotFGK", "nFGK", 20, 30, 50, 0);
        Options("nTotFTL", "nFTL", 10, 5, 15, 0);
        Options("nTotSGK", "nSGK", 20, 30, 50, 0);
        Options("nTotSTL", "nSTL", 10, 5, 15, 0);
        Options("nTotPM", "nPM", 0, 100, 500, 1000);
        data.Add("nMB", 10);

        for (int i = 0; i < RoomModes.Length; i++)
        {
            data.Add($"iGM{i}", RoomModes[i].Id);
            data.Add($"nGM{i}", RoomModes[i].Name);
        }

        int index = 0, currentMapId = 1;
        foreach (var (mode, maps) in RoomMaps)
        {
            foreach (var map in maps)
            {
                data.Add($"iM{index}", index + 1);
                data.Add($"nM{index}", map);
                data.Add($"mM{index}", mode);
                data.Add($"mBR{index}", 0);
                if (room != null && room.Mode == mode && room.Map == map) currentMapId = index + 1;
                index++;
            }
        }
        data.Add("nTotM", index);

        if (room != null)
        {
            (string Key, object Value)[] current =
            {
                ("c_Mode", room.Mode), ("c_RN", room.Name), ("c_PW", room.Password),
                ("c_MaxB", room.MaxBots), ("c_BotDiff", room.AiLevel), ("c_MaxP", room.Max),
                ("c_Wpn", room.Weapon), ("c_Time", room.Time), ("c_TDMGoal", room.TdmGoals),
                ("c_FFAGoal", room.FfaGoals), ("c_SNWGoal", room.SnwGoals), ("c_EXPRnds", room.Rounds),
                ("c_PMCRs", room.Crones), ("c_RandTeam", room.Random), ("c_Skill", room.Skill),
                ("c_BunnyHop", room.Bhop), ("c_MapID", currentMapId),
            };
            foreach (var (key, value) in current) data.Add(key, value);
        }
        return data;
    }

    // Kinukuha ang settings mula sa nMsg 51 (gawa) o 89 (palit). Ang wala sa request ay hindi binabago.
    static void ApplyRoomSettings(Room room, Dictionary<string, string> f)
    {
        string name = Get(f, "chRoomName", room.Name);
        room.Name = name.Length > 0 ? name : "Room";
        room.Map = Get(f, "chMapName", room.Map);
        room.Password = Get(f, "chPassword", room.Password);
        room.Mode = Num(f, "nGameMode", room.Mode);
        room.Max = Math.Clamp(Num(f, "nMaxPlayer", room.Max), 2, 32);
        room.Weapon = Num(f, "nWpnLimit", room.Weapon);
        room.TdmGoals = Num(f, "nTDMGoals", room.TdmGoals);
        room.FfaGoals = Num(f, "nFFAGoals", room.FfaGoals);
        room.SnwGoals = Num(f, "nSNWGoals", room.SnwGoals);
        room.TdmTime = Num(f, "nTDMTimeLimit", room.TdmTime);
        room.FfaTime = Num(f, "nFFATimeLimit", room.FfaTime);
        room.SnwTime = Num(f, "nSNWTimeLimit", room.SnwTime);
        room.Rounds = Num(f, "nEXPRounds", room.Rounds);
        room.Crones = Num(f, "nPMCrones", room.Crones);
        room.Random = Num(f, "nRandTeam", room.Random);
        room.Skill = Num(f, "nSkillEnabled", room.Skill);
        room.Bhop = Num(f, "nBunnyHop", room.Bhop);
        room.MaxBots = Num(f, "nMaxBots", room.MaxBots);
        room.AiLevel = Num(f, "nBotLevel", room.AiLevel);
    }

    static async Task OnUpdateRoomMode(Client c, Dictionary<string, string> f)
    {
        var room = Num(f, "nUpdateRoomMode") != 0
            ? Rooms.Values.FirstOrDefault(r => r.Members.Contains(c))
            : null;
        await SendAsync(c, CreateRoomDetails(room));
    }

    static async Task OnUpdateRoomSettings(Client c, Dictionary<string, string> f)
    {
        var room = Rooms.Values.FirstOrDefault(r => r.Members.Contains(c));
        if (room == null || room.Master != (c.Name ?? "Player"))
        {
            await SendAsync(c, new Packet { { "nMsg", 89 }, { "nResult", 0 } });
            return;
        }
        ApplyRoomSettings(room, f);
        await SendAsync(c, new Packet { { "nMsg", 89 }, { "nResult", 1 } });
        foreach (var member in room.Members.ToList())
            await SendAsync(member, RoomState(room, 88));
    }

    static async Task OnCreateRoom(Client c, Dictionary<string, string> f)
    {
        await LeaveRooms(c);
        var room = new Room { Id = nextRoomId++, Master = c.Name ?? "Player" };
        ApplyRoomSettings(room, f);
        Rooms[room.Id] = room;
        // Pagkatanggap nito, kusang magpapadala ang laro ng nMsg 61 (join)
        await SendAsync(c, new Packet { { "nMsg", 51 }, { "nResult", 1 }, { "nRoomID", room.Id } });
    }

    static async Task OnJoinRoom(Client c, Dictionary<string, string> f)
    {
        if (!Rooms.TryGetValue(Num(f, "nRoomID"), out var room))
        {
            await SendAsync(c, new Packet { { "nMsg", 61 }, { "nResult", 0 } });
            return;
        }
        if (!room.Members.Contains(c))
        {
            if (room.Members.Count >= room.Max)
            {
                await SendAsync(c, new Packet { { "nMsg", 61 }, { "nResult", 2 } });
                return;
            }
            // Ang gumawa ng room (master) ay hindi na hinihingan ng password
            if (room.Password.Length > 0 && c.Name != room.Master)
            {
                string typed = Get(f, "chPassword");
                if (typed != room.Password)
                {
                    await SendAsync(c, new Packet
                    {
                        { "nMsg", 61 }, { "nResult", typed.Length > 0 ? 4 : 3 }, { "nRoomID", room.Id },
                    });
                    return;
                }
            }
            await LeaveRooms(c);
            Rooms[room.Id] = room;
            room.Members.Add(c);
        }
        await SendAsync(c, RoomState(room, 61));
        foreach (var member in room.Members.ToList())
            if (member != c)
                await SendAsync(member, RoomState(room, 88));
    }

    static async Task OnLeaveRoom(Client c, Dictionary<string, string> f)
    {
        await LeaveRooms(c);
        await SendAsync(c, new Packet { { "nMsg", 63 }, { "nResult", 1 } });
    }

    static async Task OnChat(Client c, Dictionary<string, string> f)
    {
        var message = new Packet
        {
            { "nMsg", 41 }, { "nResult", 1 },
            { "strDisplayName", c.Name ?? "Player" },
            { "chMessage", Get(f, "chMessage") },
            { "nType", Num(f, "nType") },
            { "nChatColor", 0 },
        };
        foreach (var other in Players.ToList())
            await SendAsync(other, message);
    }

    static async Task OnUserList(Client c, Dictionary<string, string> f)
    {
        var data = new Packet { { "nMsg", 43 }, { "nT", Players.Count } };
        for (int i = 0; i < Players.Count; i++)
        {
            data.Add($"nI{i}", i + 1);
            data.Add($"nA{i}", 0);
            data.Add($"sN{i}", Players[i].Name ?? "Player");
            data.Add($"nL{i}", 1);
            data.Add($"bF{i}", 0);
            data.Add($"bC{i}", 0);
            data.Add($"bS{i}", 0);
            data.Add($"sC{i}", "");
        }
        await SendAsync(c, data);
    }

    // ---- Inventory (ginaya sa server.py) ----

    // Pangalan ng uniform ng bawat card (index 0..11)
    static readonly string[] UniformByType =
    {
        "m_uniform_default_usa", "m_uniform_default_usa", "m_uniform_default_usa",
        "m_uniform_default_usa", "m_uniform_default_usa", "m_uniform_default_usa",
        "m_uniform_smg_1", "m_uniform_machine_1", "m_uniform_classic_01",
        "w_uniform_helen_1", "w_uniform_Mcamo01", "w_uniform_helen_2",
    };

    static Item NewItem(int id, string category, string name, int type, int slot, int equipped = 0) => new()
    {
        id = id,
        category = category,
        name = name,
        type = type,
        slot = slot,
        equipped = equipped,
        @default = equipped,
        kills = category == "Weapon" ? 0 : -1,
    };

    // Panimulang gamit ng bagong character
    static List<Item> DefaultInventory(int type) => new()
    {
        NewItem(1001, "Weapon", "ak47", 1, 0, 1),
        NewItem(1007, "Weapon", "deserteagle", 6, 4, 1),
        NewItem(1009, "Weapon", "knifedefault", 7, 5, 1),
        NewItem(1011, "Weapon", "hegrenade", 8, 6, 1),
        NewItem(2001, "Appearance", UniformByType[Math.Clamp(type, 0, UniformByType.Length - 1)], 10, 0, 1),
    };

    static List<Item> InventoryOf(Account acc)
    {
        if (acc.inventory.Count == 0)
        {
            acc.inventory = DefaultInventory(acc.Type);
            SaveAccounts();
        }
        return acc.inventory;
    }

    static int DefaultSlot(Item it) => it.category switch
    {
        "Weapon" => it.type switch { 6 => 4, 7 => 5, 8 => 6, _ => 0 },
        "Appearance" => it.type switch { 11 => 1, 12 => 2, _ => 0 },
        _ => it.slot,
    };

    const int InventoryPageSize = 12;

    // nMsg 34 = listahan ng inventory. Request: chCategory, nPage, nItemType.
    static async Task OnInventory(Client c, Dictionary<string, string> f)
    {
        var acc = AccountOf(c);
        string cat = Get(f, "chCategory", "Weapon");
        int itemType = Num(f, "nItemType");
        var all = (acc != null ? InventoryOf(acc) : new List<Item>())
            .Where(it => it.category == cat && (itemType <= 0 || it.type == itemType)).ToList();

        int totalPages = Math.Max(1, (all.Count + InventoryPageSize - 1) / InventoryPageSize);
        int page = Math.Clamp(Num(f, "nPage", 1), 1, totalPages);
        var items = all.Skip((page - 1) * InventoryPageSize).Take(InventoryPageSize).ToList();

        var data = new Packet
        {
            { "nMsg", 34 }, { "A", cat }, { "B", page }, { "C", totalPages }, { "D", items.Count },
        };
        for (int i = 0; i < items.Count; i++)
        {
            var it = items[i];
            data.Add($"E{i}", it.id);
            data.Add($"F{i}", it.name);
            data.Add($"G{i}", it.type);
            data.Add($"H{i}", it.@default);
            data.Add($"I{i}", it.equipped);
            data.Add($"J{i}", it.expiry);
            data.Add($"K{i}", it.kills);
            data.Add($"L{i}", it.remaining);
            data.Add($"M{i}", it.Sealed);
            data.Add($"P{i}", it.slot);
        }
        await SendAsync(c, data);
    }

    // nMsg 35 = mga naka-equip na item (lobby at 3D model)
    static Packet Backpack(Account? acc)
    {
        var inv = acc != null ? InventoryOf(acc) : new List<Item>();
        var data = new Packet
        {
            { "nMsg", 35 }, { "nChar0", 1 }, { "chName0", acc?.strDisplayName ?? "Player" }, { "nRank0", 1 },
        };
        (string Category, string Prefix, int Count)[] categories =
            { ("Weapon", "nW", 9), ("Appearance", "nA", 3), ("Skill", "nS", 7), ("Tools", "nT", 3) };
        foreach (var (category, prefix, count) in categories)
        {
            for (int s = 0; s < count; s++)
            {
                var it = inv.FirstOrDefault(x => x.category == category && x.slot == s && x.equipped == 1 && x.Sealed == 0);
                data.Add($"{prefix}{s}", it?.name ?? "#E");   // "#E" = bakanteng slot (nasa interface.dll)
                data.Add($"{prefix}t{s}", it?.type ?? 0);
                data.Add($"{prefix}i{s}", it?.id ?? 0);
                for (int k = 0; k < 3; k++) data.Add($"{prefix}a{s}{k}", "");
            }
        }
        return data;
    }

    static async Task OnBackpack(Client c, Dictionary<string, string> f) =>
        await SendAsync(c, Backpack(AccountOf(c)));

    // nMsg 32 = equip (1) / unequip (2) / palit (3) / buksan (4)
    static async Task OnItemAction(Client c, Dictionary<string, string> f)
    {
        var acc = AccountOf(c);
        int action = Num(f, "nAction"), itemId = Num(f, "nInvenItemID"), targetSlot = Num(f, "nTargetSlot", -1);
        var inv = acc != null ? InventoryOf(acc) : new List<Item>();
        var target = inv.FirstOrDefault(x => x.id == itemId);

        Packet Reply(int a, int id, int result = 1) =>
            new() { { "nMsg", 32 }, { "nAction", a }, { "nResult", result }, { "nInvenItemID", id } };

        if (target == null)
        {
            await SendAsync(c, Reply(action, itemId, 0));
            return;
        }

        if (action is 1 or 3)
        {
            int slot = targetSlot >= 0 ? targetSlot : DefaultSlot(target);
            target.Sealed = 0;
            var previous = inv.FirstOrDefault(x => x != target && x.category == target.category && x.equipped == 1 && x.slot == slot);
            if (previous != null) previous.equipped = 0;
            target.equipped = 1;
            target.slot = slot;
            SaveAccounts();
            if (action == 3)
            {
                var swap = Reply(3, itemId);
                swap.Add("nEquippedID", itemId);
                swap.Add("nUnequippedID", previous?.id ?? 0);
                await SendAsync(c, swap);
            }
            else
            {
                if (previous != null) await SendAsync(c, Reply(2, previous.id));
                await SendAsync(c, Reply(1, itemId));
            }
            await SendAsync(c, Backpack(acc));
        }
        else if (action == 2)
        {
            target.equipped = 0;
            SaveAccounts();
            await SendAsync(c, Reply(2, itemId));
            await SendAsync(c, Backpack(acc));
        }
        else if (action == 4)
        {
            target.Sealed = 0;
            SaveAccounts();
            await SendAsync(c, new Packet
            {
                { "nMsg", 32 }, { "nAction", 4 }, { "nResult", 1 }, { "nInvenSlotID", itemId },
                { "chExpiryDate", target.expiry }, { "chRemainingTime", target.remaining },
            });
        }
        else
        {
            await SendAsync(c, Reply(action, itemId));
        }
    }

    // nMsg 33 = pagbili. Request: item_name, days, duration_type.
    // nResult: 1 = ok, 4 = error, 5 = kulang ang Crones, 6 = kulang ang Points
    static async Task OnPurchase(Client c, Dictionary<string, string> f)
    {
        var acc = AccountOf(c);
        string name = Get(f, "item_name");
        int days = Num(f, "days");
        int priceIndex = f.ContainsKey("duration_type")
            ? Math.Min(Num(f, "duration_type"), 4)
            : days switch { 0 => 0, 1 => 1, 3 => 2, 7 => 3, 14 or 30 => 4, _ => -1 };
        var item = Shop.FirstOrDefault(x => x.Name == name);

        Packet Fail(int result) => new() { { "nMsg", 33 }, { "nResult", result } };

        if (acc == null || item == null || priceIndex < 0 || priceIndex >= item.Prices.Length || item.Prices[priceIndex] < 0)
        {
            Console.WriteLine($"  [buy] tinanggihan: item={name} days={days}");
            await SendAsync(c, Fail(4));
            return;
        }

        int price = item.Prices[priceIndex];
        bool usesPoints = item.Cash == 1;
        int balance = usesPoints ? acc.points : acc.crones;
        if (balance < price)
        {
            await SendAsync(c, Fail(usesPoints ? 6 : 5));
            return;
        }

        balance -= price;
        if (usesPoints) acc.points = balance; else acc.crones = balance;

        var inv = InventoryOf(acc);
        var bought = NewItem(Math.Max(5000, inv.Count > 0 ? inv.Max(x => x.id) : 0) + 1, item.Category, item.Name, item.Type, 0);
        bought.Sealed = 1;
        bought.remaining = days > 0 ? $"{days} Day(s)" : "";
        bought.slot = DefaultSlot(bought);
        inv.Add(bought);
        SaveAccounts();

        Console.WriteLine($"  [buy] {acc.strDisplayName} bumili ng {name} ({price}), natira {balance}");
        await SendAsync(c, new Packet
        {
            { "nMsg", 33 }, { "nResult", 1 }, { "nCashItem", usesPoints ? 1 : 0 }, { "nBalance", balance },
        });
    }

    // nMsg 36 = player card
    static async Task OnCharacterList(Client c, Dictionary<string, string> f)
    {
        var acc = AccountOf(c);
        await SendAsync(c, new Packet
        {
            { "nMsg", 36 }, { "nCur", 1 }, { "c_name", acc?.strDisplayName ?? "Player" },
            { "c_type", acc?.Type ?? 0 }, { "c_class", 1 }, { "c_rank", 1 }, { "c_exp", 0 }, { "c_clan", "" },
        });
    }

    // nMsg 38 = Create Character. Request: chName, nCType, nSlot.
    // Sagot: nResult 1=ok, 0=maling haba ng pangalan, 2=may kapareho, 3=may bawal na simbolo.
    static async Task OnCreateCharacter(Client c, Dictionary<string, string> f)
    {
        string name = Get(f, "chName");
        int type = Num(f, "nCType");

        Console.WriteLine($"  [create character] name={name} nCType={type} gender={GenderOf(type)} " +
                          $"face={At(FaceByType, type)} hair={At(HairByType, type)} uniform={UniformByType[Math.Clamp(type, 0, UniformByType.Length - 1)]}");

        int result = 1;
        if (name.Length < 3 || name.Length > 16) result = 0;                     // HULA ang limit ng haba
        else if (!Regex.IsMatch(name, "^[A-Za-z0-9_]+$")) result = 3;
        else if (!TakenNames.Add(name)) result = 2;

        if (result != 1)
        {
            await SendAsync(c, new Packet { { "nMsg", 38 }, { "nResult", result } });
            return;
        }

        c.Name = name;
        if (c.Account != null)
        {
            Accounts[c.Account] = new Account
            {
                strDisplayName = name,
                slot_type = type,
                char_type = type,
                inventory = DefaultInventory(type),
            };
            SaveAccounts();
        }
        if (!Players.Contains(c)) Players.Add(c);
        await SendAsync(c, new Packet
        {
            { "nMsg", 38 }, { "nResult", 1 },
            { "strDisplayName", name },
            { "face_id", At(FaceByType, type) }, { "hair_id", At(HairByType, type) }, { "char_type", type },
            { "nCrones", StartCrones }, { "nPoints", StartPoints }, { "nNation", At(NationByType, type) }, { "nGender", GenderOf(type) },
            { "nSecretDocs", 0 }, { "nExpPercentage", 0 }, { "nKD", 1.0 },
            { "nClass", 0 }, { "nRank", 1 },
        });
    }

    // ===== MGA ITEM NG SHOP =====
    // Ginaya sa server.py: shop_catalog_2023.json lang ang pinagkukunan.
    // Bawat row: [category, type, name, cash, best, new, [5 presyo]]
    const int ShopPageSize = 6;          // 3x2 grid ng CShopMain

    sealed record ShopItem(string Category, int Type, string Name, int Cash, int Best, int New, int[] Prices);

    static readonly List<ShopItem> Shop = LoadShop();

    // Hinahanap ang JSON sa folder ng exe, sa mga folder sa itaas nito, at sa current folder.
    static List<ShopItem> LoadShop()
    {
        const string fileName = "shop_catalog_2023.json";
        string? path = null;
        for (var dir = new DirectoryInfo(AppContext.BaseDirectory); dir != null && path == null; dir = dir.Parent)
        {
            string candidate = Path.Combine(dir.FullName, fileName);
            if (File.Exists(candidate)) path = candidate;
        }
        if (path == null && File.Exists(fileName)) path = Path.GetFullPath(fileName);
        if (path == null)
        {
            Console.WriteLine($"  !! [shop] HINDI NAKITA ang {fileName}. Ilagay ito sa tabi ng .csproj o ng exe.");
            return new List<ShopItem>();
        }

        using var doc = System.Text.Json.JsonDocument.Parse(File.ReadAllText(path));
        var list = doc.RootElement.EnumerateArray().Select(r => new ShopItem(
            r[0].GetString()!, r[1].GetInt32(), r[2].GetString()!,
            r[3].GetInt32(), r[4].GetInt32(), r[5].GetInt32(),
            r[6].EnumerateArray().Select(p => p.GetInt32()).ToArray())).ToList();
        Console.WriteLine($"  [shop] {list.Count} item mula sa {path}");
        return list;
    }

    // nMsg 39 = OnShopItemsDataReceived. Request: chCategory, nPage, nItemType.
    //   A = category, B = page, C = kabuuang page, D = bilang ng item
    //   E{i} = pangalan, G{i} = cash (1 = Points, 0 = Crones), H{i} = uri ng item, I{i} = rank,
    //   F{j}{i} (j = 0..4) = presyo
    static async Task OnShop(Client c, Dictionary<string, string> f)
    {
        string cat = Get(f, "chCategory", "Weapon");
        int page = Math.Max(1, Num(f, "nPage", 1));
        int itemType = Num(f, "nItemType");

        var all = Shop.Where(it => it.Category == cat && (itemType <= 0 || it.Type == itemType)).ToList();

        int totalPages = Math.Max(1, (all.Count + ShopPageSize - 1) / ShopPageSize);
        page = Math.Min(page, totalPages);
        var items = all.Skip((page - 1) * ShopPageSize).Take(ShopPageSize).ToList();
        Console.WriteLine($"  [shop] category={cat} itemType={itemType} page={page}/{totalPages} items={all.Count}");

        var data = new Packet
        {
            { "nMsg", 39 }, { "nResult", 1 },
            { "A", cat }, { "B", page }, { "C", totalPages }, { "D", items.Count },
        };
        for (int i = 0; i < items.Count; i++)
        {
            var it = items[i];
            data.Add($"E{i}", it.Name);
            data.Add($"G{i}", it.Cash);
            data.Add($"H{i}", it.Type);   // uri ng item (1=rifle, 3=sniper, 7=knife...)
            data.Add($"I{i}", 0);         // rank (0 = Recruit)
            for (int j = 0; j < it.Prices.Length; j++)
                data.Add($"F{j}{i}", it.Prices[j]);
        }
        await SendAsync(c, data);
    }

    static readonly Dictionary<string, Func<Client, Dictionary<string, string>, Task>> Handlers = new()
    {
        ["100"] = OnLogin,
        ["31"] = OnChannel,
        ["32"] = OnItemAction,
        ["33"] = OnPurchase,
        ["23"] = OnKeepAlive,
        ["59"] = OnRoomList,
        ["65"] = OnReady,
        ["71"] = OnUpdateRoomMode,
        ["89"] = OnUpdateRoomSettings,
        ["51"] = OnCreateRoom,
        ["61"] = OnJoinRoom,
        ["63"] = OnLeaveRoom,
        ["41"] = OnChat,
        ["43"] = OnUserList,
        ["34"] = OnInventory,
        ["35"] = OnBackpack,
        ["36"] = OnCharacterList,
        ["38"] = OnCreateCharacter,
        ["39"] = OnShop,
    };

    // ---------------- Koneksyon ----------------
    static async Task ProcessAsync(Client client, string text)
    {
        try
        {
            string decoded = Encoding.UTF8.GetString(Convert.FromBase64String(text.Trim())).TrimEnd('\0');
            Console.WriteLine("\nNatanggap:\n " + decoded);
            var fields = ParseKeyValues(decoded);
            string msg = Get(fields, "nMsg");
            if (!Handlers.TryGetValue(msg, out var handler))
            {
                Console.WriteLine($"  !! WALA PANG SAGOT para sa nMsg={msg}");
                return;
            }
            await Gate.WaitAsync();
            try { await handler(client, fields); }
            finally { Gate.Release(); }
        }
        catch (Exception e)
        {
            Console.WriteLine("  (error sa pagproseso: " + e.Message + ")");
            Console.WriteLine("  Raw: " + text);
        }
    }

    static async Task ReceiveLoop(Client client, CancellationToken ct)
    {
        var buffer = new byte[16 * 1024];
        using var ms = new MemoryStream();
        while (client.Ws.State == WebSocketState.Open && !ct.IsCancellationRequested)
        {
            ms.SetLength(0);
            WebSocketReceiveResult r;
            do
            {
                r = await client.Ws.ReceiveAsync(new ArraySegment<byte>(buffer), ct);
                if (r.MessageType == WebSocketMessageType.Close)
                {
                    Console.WriteLine($"Nag-disconnect ang laro: {r.CloseStatus}");
                    try { await client.Ws.CloseOutputAsync(WebSocketCloseStatus.NormalClosure, "", CancellationToken.None); }
                    catch { }
                    return;
                }
                ms.Write(buffer, 0, r.Count);
            } while (!r.EndOfMessage);

            await ProcessAsync(client, Encoding.UTF8.GetString(ms.GetBuffer(), 0, (int)ms.Length));
        }
    }

    public static async Task HandleAsync(HttpContext context)
    {
        using var ws = await context.WebSockets.AcceptWebSocketAsync();
        var client = new Client(ws);

        Console.WriteLine("\n" + new string('=', 60));
        Console.WriteLine("May kumonekta mula sa laro!");
        try
        {
            await ReceiveLoop(client, context.RequestAborted);
        }
        catch (OperationCanceledException) { }
        catch (WebSocketException e)
        {
            Console.WriteLine($"Nag-disconnect ang laro: {e.Message}");
        }
        finally
        {
            await Gate.WaitAsync();
            try
            {
                Players.Remove(client);
                await LeaveRooms(client);
            }
            finally { Gate.Release(); }
        }
    }
}