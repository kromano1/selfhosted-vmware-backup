namespace VmBackup.App;

/// <summary>Made-up data for the build's window check and its pictures.</summary>
internal static class Sample
{
    private static double Hours(double h) => DateTimeOffset.UtcNow.AddHours(-h).ToUnixTimeSeconds();

    public static readonly List<Vm> Vms =
    [
        new(1, "vm-1", "web-01", "a", "Ubuntu Linux (64-bit)", "poweredOn", false, "", false, null),
        new(1, "vm-2", "camera-01", "b", "Microsoft Windows Server 2022 (64-bit)", "poweredOn", false, "", true, Hours(98)),
        new(1, "vm-3", "dc-01", "c", "Microsoft Windows Server 2022 (64-bit)", "poweredOn", false, "", true, Hours(6)),
        new(1, "vm-4", "sql-01", "d", "Microsoft Windows Server 2019 (64-bit)", "poweredOn", false, "", true, Hours(6)),
    ];

    public static readonly List<Point> Points =
        [.. Enumerable.Range(0, 5).Select(i => new Point($"p{i}", 1, "Main NAS", "d", "sql-01", "image", Hours(6 + 24 * i),
            i == 2 ? "crash" : "application", i != 4, (i + 2) * 730_000_000L, [new DiskInfo("Hard disk 1", 107_374_182_400)]))];

    public static readonly List<Entry> Files =
    [
        new("Data", "d", 0, 1_797_800_000_000_000_000), new("Logs", "d", 0, 1_797_700_000_000_000_000),
        new("orders.mdf", "f", 8_589_934_592, 1_797_850_000_000_000_000), new("orders_log.ldf", "f", 536_870_912, 1_797_850_000_000_000_000),
    ];
}
