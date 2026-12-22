using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace VmBackup;

/// <summary>An error the server explained in plain words.</summary>
public sealed class BackupException : Exception
{
    public string Code { get; } = "";
    public BackupException() { }
    public BackupException(string message) : base(message) { }
    public BackupException(string message, Exception inner) : base(message, inner) { }
    public BackupException(string message, string code) : base(message) => Code = code;
}

/// <summary>Talks to one server, whose exact certificate is pinned. The session lives only in memory.</summary>
public sealed class BackupClient : IDisposable
{
    public static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web)
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
    };

    private readonly HttpClient http;

    public BackupClient(Uri server, string fingerprint)
    {
        ArgumentNullException.ThrowIfNull(server);
        if (server.Scheme != Uri.UriSchemeHttps) throw new BackupException("The server address must start with https://");
        byte[] pin = ParseFingerprint(fingerprint);
        var handler = new SocketsHttpHandler
        {
            AllowAutoRedirect = false,
            UseCookies = false,
            ConnectTimeout = TimeSpan.FromSeconds(15),
            SslOptions = new SslClientAuthenticationOptions
            {
                EnabledSslProtocols = SslProtocols.Tls12 | SslProtocols.Tls13,
                // Only the pinned certificate is accepted, which is stricter than trusting any authority.
                RemoteCertificateValidationCallback = (_, cert, _, _) =>
                    cert is not null && CryptographicOperations.FixedTimeEquals(SHA256.HashData(cert.GetRawCertData()), pin),
            },
        };
        http = new HttpClient(handler) { BaseAddress = server, Timeout = TimeSpan.FromMinutes(5) };
        http.DefaultRequestHeaders.UserAgent.Add(new ProductInfoHeaderValue("VmBackup-Windows", "0.1"));
    }

    public static byte[] ParseFingerprint(string text)
    {
        ArgumentNullException.ThrowIfNull(text);
        string hex = new([.. text.Where(Uri.IsHexDigit)]);
        return hex.Length == 64 ? Convert.FromHexString(hex) : throw new BackupException("The fingerprint must be SHA-256 (64 hex digits)");
    }

    /// <summary>Reads a server's certificate fingerprint for a person to compare. Sends nothing.</summary>
    public static async Task<string> ReadFingerprintAsync(Uri server, CancellationToken stop = default)
    {
        ArgumentNullException.ThrowIfNull(server);
        using var tcp = new TcpClient();
        await tcp.ConnectAsync(server.Host, server.Port, stop);
        string seen = "";
        using var tls = new SslStream(tcp.GetStream(), false, (_, cert, _, _) =>
        {
            seen = cert is null ? "" : Convert.ToHexStringLower(SHA256.HashData(cert.GetRawCertData()));
            return false; // looked at, not trusted
        });
        try { await tls.AuthenticateAsClientAsync(new SslClientAuthenticationOptions { TargetHost = server.Host }, stop); }
        catch (AuthenticationException) { }
        return seen.Length > 0 ? seen : throw new BackupException("The server did not present a certificate");
    }

    public async Task SignInAsync(string name, string password, string code, CancellationToken stop = default)
    {
        var r = await SendAsync<JsonElement>(HttpMethod.Post, "api/login", new { name, password, code, client = "desktop" }, stop);
        http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", r.GetProperty("token").GetString());
    }

    public async Task SignOutAsync()
    {
        try { await SendAsync<JsonElement>(HttpMethod.Post, "api/logout", new { }); }
        finally { http.DefaultRequestHeaders.Authorization = null; }
    }

    public Task<T> GetAsync<T>(string path, CancellationToken stop = default) => SendAsync<T>(HttpMethod.Get, path, null, stop);

    public Task<T> PostAsync<T>(string path, object? body = null, CancellationToken stop = default) =>
        SendAsync<T>(HttpMethod.Post, path, body ?? new { }, stop);

    public Task DeleteAsync(string path) => SendAsync<JsonElement>(HttpMethod.Delete, path, null);

    private async Task<T> SendAsync<T>(HttpMethod method, string path, object? body, CancellationToken stop = default)
    {
        using var req = new HttpRequestMessage(method, new Uri(path, UriKind.Relative));
        if (body is not null)
        {
            // JsonContent would use chunked encoding, which the server refuses because it hides a request's size.
            req.Content = new ByteArrayContent(JsonSerializer.SerializeToUtf8Bytes(body, body.GetType(), Json));
            req.Content.Headers.ContentType = new MediaTypeHeaderValue("application/json");
        }
        using var res = await TrySendAsync(req, HttpCompletionOption.ResponseContentRead, stop);
        await EnsureAsync(res, stop);
        return await res.Content.ReadFromJsonAsync<T>(Json, stop) ?? throw new BackupException("The server sent an empty answer");
    }

    private async Task<HttpResponseMessage> TrySendAsync(HttpRequestMessage req, HttpCompletionOption how, CancellationToken stop)
    {
        try { return await http.SendAsync(req, how, stop); }
        catch (HttpRequestException e) when (e.InnerException is AuthenticationException)
        {
            throw new BackupException("The server's certificate is not the one you trusted. If nobody replaced it, someone may be " +
                                      "intercepting the connection.", e);
        }
        catch (HttpRequestException e) { throw new BackupException($"Cannot reach the server: {e.Message}", e); }
    }

    private static async Task EnsureAsync(HttpResponseMessage res, CancellationToken stop)
    {
        if (res.IsSuccessStatusCode) return;
        string message = $"The server answered {(int)res.StatusCode}", code = "";
        try
        {
            var j = await res.Content.ReadFromJsonAsync<JsonElement>(stop);
            if (j.TryGetProperty("error", out var e)) message = e.GetString() ?? message;
            if (j.TryGetProperty("code", out var c)) code = c.GetString() ?? "";
        }
        catch (JsonException) { }
        if (res.StatusCode == HttpStatusCode.Unauthorized && code.Length == 0) code = "signed_out";
        throw new BackupException(message, code);
    }

    /// <summary>Saves a download beside its target first, so a broken transfer never looks complete.</summary>
    public async Task DownloadAsync(string path, string target, IProgress<long>? progress = null, CancellationToken stop = default)
    {
        string part = target + ".part";
        using var req = new HttpRequestMessage(HttpMethod.Get, new Uri(path, UriKind.Relative));
        using var res = await TrySendAsync(req, HttpCompletionOption.ResponseHeadersRead, stop);
        await EnsureAsync(res, stop);
        try
        {
            await using (var src = await res.Content.ReadAsStreamAsync(stop))
            await using (var dst = new FileStream(part, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 17))
            {
                byte[] buf = new byte[1 << 17];
                long done = 0;
                for (int n; (n = await src.ReadAsync(buf, stop)) > 0;)
                {
                    await dst.WriteAsync(buf.AsMemory(0, n), stop);
                    progress?.Report(done += n);
                }
            }
            File.Move(part, target, true);
        }
        catch
        {
            File.Delete(part);
            throw;
        }
    }

    public void Dispose() => http.Dispose();
}
