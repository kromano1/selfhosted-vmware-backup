using System.Diagnostics;
using System.Security.Cryptography;

namespace VmBackup;

/// <summary>Replaces this program with the copy the backup server holds. The server got that copy from a signed release,
/// and it arrives over the connection whose certificate is pinned.</summary>
public static class SelfUpdate
{
    /// <summary>The server's copy, if it is newer than this program.</summary>
    public static async Task<AppRelease?> FindAsync(BackupClient client, Version mine, CancellationToken stop = default)
    {
        ArgumentNullException.ThrowIfNull(client);
        var r = await client.GetAsync<AppRelease>("api/app/windows", stop);
        return Version.TryParse(r.Version, out var theirs) && theirs > new Version(mine.Major, mine.Minor, Math.Max(0, mine.Build)) ? r : null;
    }

    public static async Task InstallAsync(BackupClient client, AppRelease release, string program, CancellationToken stop = default)
    {
        ArgumentNullException.ThrowIfNull(client);
        ArgumentNullException.ThrowIfNull(release);
        string fresh = program + ".new";
        try
        {
            await client.DownloadAsync("api/app/windows/file", fresh, null, stop);
            string hash;
            await using (var f = File.OpenRead(fresh)) hash = Convert.ToHexStringLower(await SHA256.HashDataAsync(f, stop));
            if (hash != release.Sha256) throw new BackupException("The new version was damaged on the way. Try again.");
            Swap(fresh, program);
        }
        catch (Exception e) when (e is UnauthorizedAccessException or IOException)
        {
            throw new BackupException($"This program cannot replace itself in {Path.GetDirectoryName(program)}. Move it to a folder you own, " +
                                      $"such as Documents, and try again. ({e.Message})", e);
        }
        finally { TryDelete(fresh); }
    }

    /// <summary>Windows lets a running program be renamed but not overwritten, so the old one steps aside.</summary>
    public static void Swap(string fresh, string program)
    {
        string old = program + ".old";
        File.Move(program, old, true);
        try { File.Move(fresh, program); }
        catch
        {
            File.Move(old, program);
            throw;
        }
    }

    public static void Restart(string program) => Process.Start(new ProcessStartInfo(program) { UseShellExecute = false })?.Dispose();

    /// <summary>Removes what the last update left behind. The old program may still be closing.</summary>
    public static async Task CleanUpAsync(string program)
    {
        for (int i = 0; i < 20 && File.Exists(program + ".old") && !TryDelete(program + ".old"); i++) await Task.Delay(500);
    }

    private static bool TryDelete(string file)
    {
        try { File.Delete(file); return true; }
        catch (Exception e) when (e is UnauthorizedAccessException or IOException) { return false; }
    }
}
