using System.ComponentModel;
using System.Diagnostics;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;
using Forms = System.Windows.Forms;

namespace VmBackup.App;

public partial class MainWindow : Window
{
    private readonly DispatcherTimer timer = new() { Interval = TimeSpan.FromSeconds(5) };
    private readonly Forms.NotifyIcon tray = new() { Icon = System.Drawing.SystemIcons.Shield, Text = "VMware Backup" };
    private BackupClient? client;
    private Me? me;
    private IReadOnlyList<Vm> vms = [];
    private IReadOnlyList<Point> points = [];
    private long lastSeenRun = -1;
    private bool busy;
    private AppRelease? release;

    public MainWindow()
    {
        InitializeComponent();
        timer.Tick += async (_, _) => await RefreshAsync(false);
        tray.DoubleClick += (_, _) => { Show(); WindowState = WindowState.Normal; Activate(); };
    }

    internal MainWindow WithSample()
    {
        (vms, points) = (Sample.Vms, Sample.Points);
        Headline.Text = "2 of 4 virtual machines are protected";
        Who.Text = "Signed in as alex (admin)";
        ShowVms();
        Vms.SelectedItem = vms[3];
        Points.SelectedIndex = 0;
        RestoreButton.IsEnabled = true;
        Tell("Version 9.9.9 of this app is ready.", "Update and restart");
        return this;
    }

    public void SignIn()
    {
        timer.Stop();
        var w = new SignInWindow { Owner = this };
        if (w.ShowDialog() != true || w.Client is null || w.Me is null)
        {
            Close();
            return;
        }
        (client, me, lastSeenRun) = (w.Client, w.Me, -1);
        Who.Text = $"Signed in as {me.Name} ({me.Role})";
        RunButton.IsEnabled = me.Can.Contains("run");
        tray.Visible = true;
        timer.Start();
        _ = RefreshAsync(true);
        _ = Try(LookForNewsAsync);
    }

    /// <summary>A newer app is offered first, because an old app may not suit a newer server.</summary>
    private async Task LookForNewsAsync()
    {
        News.Visibility = Visibility.Collapsed;
        if (client is null || me is null) return;
        try { release = await SelfUpdate.FindAsync(client, typeof(MainWindow).Assembly.GetName().Version ?? new Version(0, 0)); }
        catch (BackupException e) when (e.Code != "signed_out") { release = null; } // an older server has no copy to offer
        if (release is not null) Tell($"Version {release.Version} of this app is ready.", "Update and restart");
        else if (!string.IsNullOrEmpty(me.Update)) Tell($"Version {me.Update} of the server is available.", "Open the console to update");
    }

    private void Tell(string text, string button)
    {
        (NewsText.Text, NewsButton.Content, News.Visibility) = (text, button, Visibility.Visible);
    }

    private async void OnNews(object sender, RoutedEventArgs e)
    {
        if (client is null) return;
        if (release is null) { OpenConsole("/#updates"); return; }
        if (Environment.ProcessPath is not { } program) return;
        NewsButton.IsEnabled = false;
        NewsText.Text = $"Downloading version {release.Version}\u2026";
        await Try(async () =>
        {
            await SelfUpdate.InstallAsync(client, release, program);
            try { await client.SignOutAsync(); } catch (BackupException) { }
            SelfUpdate.Restart(program);
            Close();
        });
        NewsButton.IsEnabled = true;
        NewsText.Text = $"Version {release.Version} of this app is ready.";
    }

    private async Task Try(Func<Task> work)
    {
        try { await work(); }
        catch (BackupException e) when (e.Code == "signed_out") { client?.Dispose(); client = null; SignIn(); }
        catch (BackupException e) { System.Windows.MessageBox.Show(this, e.Message, "VMware Backup", MessageBoxButton.OK, MessageBoxImage.Warning); }
    }

    private async Task RefreshAsync(bool all)
    {
        if (client is null || busy) return;
        busy = true;
        try
        {
            var runs = await client.GetAsync<List<Run>>("api/runs?limit=100");
            Notify(runs);
            if (all || Tabs.SelectedIndex == 2) Swap(Runs, runs, r => r.Id);
            if (all || Tabs.SelectedIndex == 1) Swap(Jobs, await client.GetAsync<List<Job>>("api/jobs"), j => j.Id);
            if (all)
            {
                (vms, points) = (await client.GetAsync<List<Vm>>("api/vms"), await client.GetAsync<List<Point>>("api/points"));
                var scope = vms.Where(v => !v.Excluded).ToList();
                int good = scope.Count(v => v.Status == "Protected"), have = scope.Count(v => v.Last is not null);
                Headline.Text = (good == scope.Count ? $"All {good} virtual machines are protected" : $"{have} of {scope.Count} virtual machines have a backup, {good} up to date")
                    + (scope.Count < vms.Count ? $", {vms.Count - scope.Count} excluded" : "");
                ShowVms();
            }
            if (Tabs.SelectedIndex == 2) await ShowRunAsync();
        }
        catch (BackupException e) when (e.Code == "signed_out")
        {
            client.Dispose();
            client = null;
            _ = Dispatcher.BeginInvoke(SignIn);
        }
        catch (BackupException e) { Headline.Text = e.Message; }
        finally { busy = false; }
    }

    private static void Swap<T, TKey>(DataGrid g, IReadOnlyList<T> rows, Func<T, TKey> key) where T : class
    {
        object? was = g.SelectedItem is T t ? key(t) : null;
        g.ItemsSource = rows;
        if (was is not null) g.SelectedItem = rows.FirstOrDefault(r => Equals(key(r), was));
    }

    private void Notify(List<Run> runs)
    {
        long newest = runs.Where(r => !r.Live).Select(r => r.Id).DefaultIfEmpty(0).Max();
        if (lastSeenRun >= 0)
            foreach (var r in runs.Where(r => r.Id > lastSeenRun && r.Status == "failed"))
                tray.ShowBalloonTip(10000, $"{r.Title} failed", r.Error.Length > 0 ? r.Error : "Open Activity for details.", Forms.ToolTipIcon.Error);
        lastSeenRun = Math.Max(lastSeenRun, newest);
    }

    private void ShowVms() => Swap(Vms, vms.Where(v => v.Name.Contains(Find.Text, StringComparison.CurrentCultureIgnoreCase))
        .OrderBy(v => v.Status switch { "No job" => 0, "Out of date" or "No backup yet" => 1, "Protected" => 2, _ => 3 }).ThenBy(v => v.Name).ToList(), v => v.Key);

    private void OnFind(object sender, TextChangedEventArgs e) => ShowVms();

    private void OnVm(object sender, SelectionChangedEventArgs e)
    {
        if (Vms.SelectedItem is not Vm v) return;
        var mine = points.Where(p => p.VmKey == v.Key && p.Kind != "damaged").ToList();
        PointsTitle.Text = mine.Count > 0 ? $"Restore points for {v.Name}" : $"{v.Name} has no restore points yet";
        Swap(Points, mine, p => p.Id);
    }

    private void OnPoint(object sender, SelectionChangedEventArgs e) =>
        RestoreButton.IsEnabled = Points.SelectedItem is Point && me?.Can.Contains("restore") == true;

    private void OnRestoreDouble(object sender, MouseButtonEventArgs e) { if (RestoreButton.IsEnabled) OnRestore(sender, e); }

    private async void OnRestore(object sender, RoutedEventArgs e)
    {
        if (client is null || Points.SelectedItem is not Point p) return;
        await Try(async () =>
        {
            var w = new RestoreWindow { Owner = this };
            await w.LoadAsync(client, p);
            if (w.ShowDialog() != true) return;
            if (w.OpenFiles)
            {
                var f = new FilesWindow { Owner = this };
                f.Open(client, p);
                f.Show();
            }
            else Tabs.SelectedIndex = 2;
        });
    }

    private async void OnRunJob(object sender, RoutedEventArgs e)
    {
        if (client is null || Jobs.SelectedItem is not Job j) return;
        await Try(async () => { await client.PostAsync<Started>($"api/jobs/{j.Id}/run"); Tabs.SelectedIndex = 2; });
    }

    private async void OnCancelRun(object sender, RoutedEventArgs e)
    {
        if (client is null || Runs.SelectedItem is not Run { Live: true } r) return;
        if (System.Windows.MessageBox.Show(this, $"Cancel {r.Title}? VMs that are finished keep their new backup.", Title, MessageBoxButton.YesNo,
            MessageBoxImage.Question, MessageBoxResult.No) != MessageBoxResult.Yes) return;
        await Try(async () => { await client.PostAsync<object>($"api/runs/{r.Id}/cancel"); await RefreshAsync(true); });
    }

    private async void OnPauseRun(object sender, RoutedEventArgs e)
    {
        if (client is null || Runs.SelectedItem is not Run r || PauseButton.Tag is not string what) return;
        await Try(async () => { await client.PostAsync<object>($"api/runs/{r.Id}/{what}"); await RefreshAsync(true); });
    }

    private async void OnRun(object sender, SelectionChangedEventArgs e) => await Try(ShowRunAsync);

    private async Task ShowRunAsync()
    {
        if (client is null || Runs.SelectedItem is not Run r) return;
        var full = await client.GetAsync<Run>($"api/runs/{r.Id}");
        if ((Runs.SelectedItem as Run)?.Id != full.Id) return;
        Progress.Value = full.Live ? full.Percent : 100;
        PaceText.Text = full.Pace;
        var may = me?.Can.Contains("run") == true;
        PauseButton.Tag = full.PauseAction;
        PauseButton.Content = full.Paused ? "Resume this run" : "Pause this run";
        PauseButton.IsEnabled = may && full.PauseAction is not null;
        CancelButton.IsEnabled = may && full.Live && !full.Stats.Stopping;
        var lines = full.Stats.Items.Select(i => $"{i.Name}: {VmBackup.Text.State(i.Status)} {i.Error}")
            .Concat((full.Log ?? []).Select(l => $"{VmBackup.Text.When(l.Ts)}  {l.Msg}"));
        LogText.Text = string.Join(Environment.NewLine, lines);
    }

    private async void OnTab(object sender, SelectionChangedEventArgs e) { if (ReferenceEquals(e.Source, Tabs)) await RefreshAsync(false); }

    private async void OnRefresh(object sender, RoutedEventArgs e) => await RefreshAsync(true);

    private void OnConsole(object sender, RoutedEventArgs e) => OpenConsole("/");

    private static void OpenConsole(string page)
    {
        // Only an https address that already passed validation reaches the shell.
        if (Uri.TryCreate(Settings.Load().Server, UriKind.Absolute, out var u) && u.Scheme == Uri.UriSchemeHttps)
            Process.Start(new ProcessStartInfo(new Uri(u, page).AbsoluteUri) { UseShellExecute = true })?.Dispose();
    }

    private async void OnSignOut(object sender, RoutedEventArgs e)
    {
        if (client is { } c)
        {
            client = null;
            try { await c.SignOutAsync(); } catch (BackupException) { }
            c.Dispose();
        }
        SignIn();
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        timer.Stop();
        tray.Dispose();
        client?.Dispose();
        base.OnClosing(e);
    }
}
