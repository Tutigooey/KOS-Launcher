using System.Numerics;
using System.Security.Cryptography;
using System.Text;

static class LauncherServer
{
    const string GameDir = @"C:\KS_Work\Game";

    // para sa launcher <-> server channel
    static readonly byte[] TransportKey = Encoding.ASCII.GetBytes("ASHCX12460AXZAO0");

    // Mga base string na nakita sa IDA (sub_10062F80)
    static readonly byte[] BaseKey = Encoding.ASCII.GetBytes("EuCXjEqqbbaG1EQFYlU0z4ymsOL8Hjbz"); // 32 bytes
    static readonly byte[] BaseIv = Encoding.ASCII.GetBytes("x71GB8bSLCRYfb9z");                  // 16 bytes

    public static async Task HandleAsync(HttpContext context)
    {
        var request = context.Request;
        if (!HttpMethods.IsGet(request.Method))
        {
            context.Response.StatusCode = 501;
            return;
        }

        Console.WriteLine("\n" + new string('=', 60));
        Console.WriteLine($"GET {request.Path}{request.QueryString}");

        string xml;
        switch (request.Query["action"].FirstOrDefault())
        {
            case "server_details":
                xml = ServerDetails();
                break;
            case "cert":
                xml = Cert(request.Query["verify"].FirstOrDefault() ?? "");
                break;
            default:
                Console.WriteLine("  !! Hindi kilalang action");
                context.Response.StatusCode = 404;
                return;
        }

        Console.WriteLine("  Sagot (bago i-encrypt):\n" + xml);
        byte[] body = EncryptTransport(xml);
        context.Response.ContentType = "text/plain";
        context.Response.ContentLength = body.Length;
        await context.Response.Body.WriteAsync(body);
    }

    // AES-128-ECB / PKCS7, tapos base64
    static byte[] EncryptTransport(string xml)
    {
        using var aes = Aes.Create();
        aes.Key = TransportKey;
        byte[] encrypted = aes.EncryptEcb(Encoding.UTF8.GetBytes(xml), PaddingMode.PKCS7);
        return Encoding.ASCII.GetBytes(Convert.ToBase64String(encrypted));
    }

    static string Md5File(string path) =>
        Convert.ToHexString(MD5.HashData(File.ReadAllBytes(path)));

    static uint Crc32CFile(string path)
    {
        uint crc = 0xFFFFFFFF;
        foreach (byte b in File.ReadAllBytes(path))
            crc = BitOperations.Crc32C(crc, b);
        return crc ^ 0xFFFFFFFF;
    }

    // ---------- Certificate key derivation (sub_10062F80) ----------
    static string MakeCertKey() => RandomNumberGenerator.GetString(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", 32);

    static (byte[] Key, byte[] Iv) DeriveKeyIv(string certKey)
    {
        byte[] ck = Encoding.ASCII.GetBytes(certKey);
        byte[] key = (byte[])BaseKey.Clone();
        foreach (int i in new[] { 1, 3, 9, 27 })
            key[i] = ck[i];
        byte[] iv = (byte[])BaseIv.Clone();
        foreach (int j in new[] { 1, 2, 4, 8 })
            iv[j] = ck[(j + 1) % 32];
        return (key, iv);
    }

    static byte[] BuildClientCrt(string certKey)
    {
        // Config na babasahin ng ks.exe pagkatapos i-decrypt.
        // NOTE: ServerAddress ay dapat magsimula sa "ws://" o "wss://"
        // (entry.dll sub_10048A80), kung hindi "Wrong server data".
        string[] lines =
        {
            "\"ServerData\"",
            "{",
            "    \"VerifyCode\"            \"1\"",
            "    \"ServerAddress\"         \"ws://127.0.0.1:27015\"",
            "    \"ScreenShotUploadURL\"   \"http://killersource.net/upload.php\"",
            "    \"AvatarLinkSmall\"       \"http://killersource.net/avatar/small/\"",
            "    \"AvatarLinkMedium\"      \"http://killersource.net/avatar/medium/\"",
            "    \"AvatarLinkLarge\"       \"http://killersource.net/avatar/large/\"",
            "    \"NewsURL\"               \"http://killersource.net/news.php\"",
            "    \"ClanIconBig\"           \"http://killersource.net/clanicon/big/\"",
            "    \"ClanIconSmall\"         \"http://killersource.net/clanicon/small/\"",
            "}",
            "\0",
        };
        // "\n" lang ang line ending, gaya ng sa Python
        byte[] data = Encoding.UTF8.GetBytes(string.Join("\n", lines));

        var (key, iv) = DeriveKeyIv(certKey);
        using var aes = Aes.Create();
        aes.Key = key;                                        // AES-256
        return aes.EncryptCbc(data, iv, PaddingMode.PKCS7);
    }

    // ---------- Mga sagot ----------
    static string ServerDetails()
    {
        string launcherMd5 = Md5File(Path.Combine(GameDir, "KSLauncher.exe"));
        uint ksCrc = Crc32CFile(Path.Combine(GameDir, "ks.exe"));
        return $"""
            <xml>
              <ServerInfo>
                <DownloadURL>http://gameserver2.killersource.net:8080/files</DownloadURL>
                <ServerStatus>1</ServerStatus>
                <ServerStatusReason></ServerStatusReason>
                <LauncherMD5>{launcherMd5}</LauncherMD5>
              </ServerInfo>
              <FileList>
                <File>
                  <Path>\ks.exe</Path>
                  <CRC32>{ksCrc}</CRC32>
                  <ZipName></ZipName>
                  <ExtractDir></ExtractDir>
                </File>
              </FileList>
            </xml>
            """.ReplaceLineEndings("\n");
    }

    static string Cert(string hwid)
    {
        try
        {
            Console.WriteLine("  HWID: " + Encoding.UTF8.GetString(Convert.FromBase64String(hwid)));
        }
        catch (FormatException) { }

        string certKey = MakeCertKey();
        string certEnc = Convert.ToBase64String(BuildClientCrt(certKey));
        Console.WriteLine("  Bagong CertKey: " + certKey);

        return $"""
            <xml>
              <CertificateData>
                <Banned>0</Banned>
                <UnbanRegistry>1</UnbanRegistry>
                <CertEnc>{certEnc}</CertEnc>
                <CertKey>{certKey}</CertKey>
              </CertificateData>
            </xml>
            """.ReplaceLineEndings("\n");
    }
}
