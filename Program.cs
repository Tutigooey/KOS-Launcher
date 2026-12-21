// KS Server: iisang app para sa launcher (HTTP, port 8080) at game server (WebSocket, port 27015)

var builder = WebApplication.CreateBuilder(args);

builder.WebHost.ConfigureKestrel(k =>
{
    k.ListenAnyIP(8080);    // launcher: server_details / cert
    k.ListenAnyIP(27015);   // laro: WebSocket lobby
});

var app = builder.Build();

app.UseWebSockets(new WebSocketOptions { KeepAliveInterval = TimeSpan.FromSeconds(30) });

// Port 27015 = game server; ang iba (8080) = launcher server
app.Use(async (context, next) =>
{
    if (context.Connection.LocalPort == 27015)
    {
        if (context.WebSockets.IsWebSocketRequest)
            await GameServer.HandleAsync(context);
        else
            context.Response.StatusCode = 400;
        return;
    }
    await next();
});

app.Run(LauncherServer.HandleAsync);

Console.WriteLine("KS Server tumatakbo: launcher HTTP sa port 8080, game WebSocket sa port 27015");
app.Run();
