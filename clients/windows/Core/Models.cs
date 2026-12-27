using System.Globalization;

namespace VmBackup;

public sealed record Me(string Name, string Role, bool MustChange, bool NeedMfa, IReadOnlyList<string> Can, string Version, string? Update, bool Mfa = false);

public sealed record AppRelease(string Version, long Size, string Sha256);

public sealed record Vm(int Vcenter, string Moref, string Name, string Key, string Guest, string Power, bool Excluded, string Why,
    bool Covered, double? Last, bool? Late = null)
{
    public string Status => Excluded ? Why : !Covered ? "No job" : Last is null ? "No backup yet" : (Late ?? (Last is null || Text.Age(Last) > TimeSpan.FromDays(2))) ? "Out of date" : "Protected";
    public string Newest => Text.Ago(Last);
}

public sealed record DiskInfo(string Label, long Capacity);

public sealed record Point(string Id, int Repo, string RepoName, string VmKey, string VmName, string Kind, double Created,
    string? Consistency, bool Incremental, long Stored, IReadOnlyList<DiskInfo> Disks)
{
    public string Taken => Text.When(Created);
    public string Quality => Consistency switch { "application" => "Application-consistent", "filesystem" => "Filesystem-consistent", _ => "Crash-consistent" };
    public string NewData => Text.Size(Stored);
    public string Holds => Kind == "files" ? "Files" : $"{Disks.Count} disk(s), {Text.Size(Disks.Sum(d => d.Capacity))}";
}

public sealed record LastRun(long Id, string Status, double Started, double? Ended);

public sealed record Job(int Id, string Name, bool Enabled, double? NextRun, LastRun? Last)
{
    public string LastText => Last is null ? "Not yet" : $"{Text.State(Last.Status)}, {Text.Ago(Last.Started)}";
    public string NextText => NextRun is null ? "None" : Text.When(NextRun);
}

public sealed record RunItem(string Name, string Status, string? Error);
public sealed record RunStats(long Read, long Stored, long Total, long Done, IReadOnlyList<RunItem> Items,
    long? Speed = null, long? Left = null, bool More = false, string? Now = null, long? Elapsed = null, double? Percent = null, int Vms = 0,
    Hold? Paused = null, bool Stopping = false, bool CanPause = false);
/// <summary>Who paused a run, and when it goes on by itself.</summary>
public sealed record Hold(string By, double Until);
public sealed record LogLine(double Ts, string Level, string Msg);

public sealed record Run(long Id, string Kind, string Title, string Status, double Started, double? Ended, string User, string Error,
    RunStats Stats, IReadOnlyList<LogLine>? Log, bool Download)
{
    public bool Live => Status is "running" or "queued";
    public bool Paused => Live && Stats is { Paused: not null, Stopping: false };
    /// <summary>What the button does: a paused run can go on, and only some work can wait.</summary>
    public string? PauseAction => Status != "running" || Stats.Stopping || !Stats.CanPause ? null : Paused ? "resume" : "pause";
    public string State => !Live ? Text.State(Status) : Stats.Stopping ? "Cancelling" : Paused ? "Paused" : Text.State(Status);
    public string StartedText => Text.When(Started);
    /// <summary>How far, how fast and how much longer, once the server can tell.</summary>
    public string Pace => !Live ? "" : string.Join("\n", new[] { Paused ? $"Paused by {Stats.Paused!.By}. It continues by itself {Text.When(Stats.Paused.Until)}" : Stats.Now, Numbers }.Where(x => !string.IsNullOrEmpty(x)));
    private string Numbers => Stats.Total <= 100 ? (Stats.Done > 0 ? $"{Text.Size(Stats.Done)} so far" : "")
        : $"{Percent:0}%, {Text.Size(Stats.Done)} {(Stats.More ? "so far" : $"of {Text.Size(Stats.Total)}")}"
        + (Stats.Vms > 1 ? $", VM {Math.Clamp(Stats.Items.Count, 1, Stats.Vms)} of {Stats.Vms}" : "")
        + (Stats.Speed is { } s ? $", {Text.Size(s)}/s" : "")
        + (Stats.Left is { } l && !Stats.More ? $", {Text.Left(l)}" : "");
    public double Percent => Stats.Percent ?? (Stats.Total > 0 ? Math.Min(100, 100.0 * Stats.Done / Stats.Total) : 0);
}

public sealed record Started(long Run);
public sealed record Opened(string Id);
public sealed record Volume(string Id, string Fs, string Name, string Label, long Size)
{
    public string Display => Label.Length > 0 ? $"{Name} ({Label}), {Text.Size(Size)}" : $"{Name}, {Text.Size(Size)}";
}
public sealed record BrowseState(string State, string Error, string Os, IReadOnlyList<Volume> Volumes);

public sealed record Entry(string P, string K, long S, long T)
{
    public bool IsFolder => K == "d";
    public string Size => IsFolder ? "" : Text.Size(S);
    public string Modified => T > 0 ? DateTimeOffset.FromUnixTimeMilliseconds(T / 1_000_000).LocalDateTime.ToString("g", CultureInfo.CurrentCulture) : "";
}

public sealed record Named(string Id, string Name, long? Free)
{
    public string Display => Free is null ? Name : $"{Name}, {Text.Size(Free.Value)} free";
}
public sealed record Targets(IReadOnlyList<Named> Hosts, IReadOnlyList<Named> Datastores, IReadOnlyList<Named> Networks);
public sealed record VCenter(int Id, string Name);

public sealed record Nic(string Network, string Mac, string? Id);

/// <summary>What the VM of a restore point is or was like: kept when it is restored in place, and the start for changes.</summary>
public sealed record Origin(int Vcenter, bool Exists, string Blocked, IReadOnlyList<string> Lost, IReadOnlyList<string> Need, string Name,
    string? Host, string HostName, string? Datastore, string DatastoreName, string FolderName, IReadOnlyList<Nic> Nics, int Cpus, long MemoryMb)
{
    public string Settings => string.Join("\n", $"Name: {Name}", $"Host: {HostName}", $"Datastore: {DatastoreName}",
        $"Folder: {(FolderName.Length > 0 ? FolderName : "Top level")}",
        $"Network: {(Nics.Count > 0 ? string.Join(", ", Nics.Select(n => n.Network)) : "None")}", $"Hardware: {Cpus} CPUs, {MemoryMb / 1024.0:0.##} GB memory");
}

/// <summary>Numbers and times in words.</summary>
public static class Text
{
    public static TimeSpan Age(double? unix) => DateTimeOffset.UtcNow - DateTimeOffset.FromUnixTimeSeconds((long)(unix ?? 0));

    public static string When(double? unix) => unix is null ? "Never"
        : DateTimeOffset.FromUnixTimeSeconds((long)unix).LocalDateTime.ToString("ddd d MMM, HH:mm", CultureInfo.CurrentCulture);

    public static string Ago(double? unix)
    {
        if (unix is null) return "Never";
        var a = Age(unix);
        return a.TotalMinutes < 1 ? "just now" : a.TotalHours < 1 ? $"{a.TotalMinutes:0} min ago"
            : a.TotalDays < 1 ? $"{a.TotalHours:0} h ago" : $"{a.TotalDays:0} days ago";
    }

    public static string Left(long seconds) => seconds < 60 ? "less than a minute left"
        : string.Create(CultureInfo.CurrentCulture, $"about {(seconds < 5400 ? $"{Math.Round(seconds / 60.0)} min" : $"{seconds / 3600.0:0.0} h")} left");

    public static string Size(long n)
    {
        string[] u = ["B", "KB", "MB", "GB", "TB"];
        double v = n;
        int i = 0;
        for (; v >= 1000 && i < 4; i++) v /= 1000;
        return string.Create(CultureInfo.CurrentCulture, $"{(v >= 100 || i < 2 ? Math.Round(v) : Math.Round(v, 1))} {u[i]}");
    }

    public static string State(string s) => s switch
    {
        "success" => "Succeeded", "warning" => "Finished with warnings", "failed" => "Failed", "running" => "Running",
        "queued" => "Waiting", "cancelled" => "Cancelled", _ => s,
    };

    /// <summary>Makes a name from a guest safe to use as a file name on this PC.</summary>
    public static string SafeFileName(string name)
    {
        ArgumentNullException.ThrowIfNull(name);
        const string bad = "<>:\"/\\|?*";
        string s = new([.. name.Select(c => c < 32 || bad.Contains(c, StringComparison.Ordinal) ? '_' : c)]);
        s = s.TrimEnd('.', ' ');
        string stem = s.Split('.')[0].ToUpperInvariant();
        bool device = stem is "CON" or "PRN" or "AUX" or "NUL" || (stem.Length == 4 && (stem.StartsWith("COM", StringComparison.Ordinal)
            || stem.StartsWith("LPT", StringComparison.Ordinal)) && char.IsAsciiDigit(stem[3]));
        return s.Length == 0 || device ? "_" + s : s;
    }
}
