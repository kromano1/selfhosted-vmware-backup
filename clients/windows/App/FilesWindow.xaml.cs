using System.ComponentModel;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

namespace VmBackup.App;

public partial class FilesWindow : Window
{
    private readonly CancellationTokenSource stop = new();
    private BackupClient? client;
    private string session = "", volume = "", path = "/";

    public FilesWindow() => InitializeComponent();

    internal FilesWindow WithSample()
    {
        Title = "Files in sql-01";
        Volumes.ItemsSource = new List<Volume> { new("v", "ntfs", "D:", "SQL", 107_374_182_400) };
        Grid.ItemsSource = Sample.Files;
        Where.Text = "/MSSQL";
        Note.Text = "Double-click a folder to open it";
        return this;
    }

    public async void Open(BackupClient c, Point p)
    {
        ArgumentNullException.ThrowIfNull(c);
        ArgumentNullException.ThrowIfNull(p);
        client = c;
        Title = $"Files in {p.VmName}, {p.Taken}";
        await Try(async () =>
        {
            session = (await c.PostAsync<Opened>("api/browse", new { repo = p.Repo, vm_key = p.VmKey, point = p.Id }, stop.Token)).Id;
            BrowseState s;
            while ((s = await c.GetAsync<BrowseState>($"api/browse/{session}", stop.Token)).State == "opening") await Task.Delay(700, stop.Token);
            if (s.State == "failed") throw new BackupException(s.Error);
            if (s.Volumes.Count == 0) throw new BackupException("No readable file system was found. ReFS, BitLocker and LUKS volumes cannot be opened this way.");
            Volumes.ItemsSource = s.Volumes;
            Volumes.SelectedIndex = 0;
        });
    }

    private async Task Try(Func<Task> work)
    {
        try { await work(); }
        catch (OperationCanceledException) { }
        catch (BackupException e) { Note.Text = e.Message; }
        catch (IOException e) { Note.Text = e.Message; }
        catch (UnauthorizedAccessException e) { Note.Text = e.Message; }
    }

    private Task ListAsync(string to) => Try(async () =>
    {
        var rows = await client!.GetAsync<List<Entry>>(
            $"api/browse/{session}/ls?volume={Uri.EscapeDataString(volume)}&path={Uri.EscapeDataString(to)}", stop.Token);
        path = to;
        Grid.ItemsSource = rows;
        Where.Text = to;
        Up.IsEnabled = to != "/";
        Note.Text = rows.Count == 0 ? "This folder is empty" : "Double-click a folder to open it";
    });

    private string Full(Entry e) => (path == "/" ? "" : path) + "/" + e.P;

    private async void OnVolume(object sender, SelectionChangedEventArgs e)
    {
        if (client is null || Volumes.SelectedItem is not Volume v) return;
        volume = v.Id;
        await ListAsync("/");
    }

    private async void OnUp(object sender, RoutedEventArgs e) => await ListAsync(path.LastIndexOf('/') is > 0 and var i ? path[..i] : "/");

    private async void OnOpen(object sender, MouseButtonEventArgs e) { if (Grid.SelectedItem is Entry { IsFolder: true } x) await ListAsync(Full(x)); }

    private async void OnKey(object sender, System.Windows.Input.KeyEventArgs e)
    {
        if (e.Key == Key.Enter && Grid.SelectedItem is Entry { IsFolder: true } x) { e.Handled = true; await ListAsync(Full(x)); }
        else if (e.Key == Key.Back && Up.IsEnabled) { e.Handled = true; OnUp(sender, e); }
    }

    private void OnPick(object sender, SelectionChangedEventArgs e) => Save.IsEnabled = Grid.SelectedItems.Count > 0;

    private async void OnSave(object sender, RoutedEventArgs e)
    {
        var chosen = Grid.SelectedItems.Cast<Entry>().ToList();
        if (client is null || chosen.Count == 0) return;
        bool single = chosen.Count == 1 && !chosen[0].IsFolder;
        var ask = new Microsoft.Win32.SaveFileDialog
        {
            FileName = single ? Text.SafeFileName(chosen[0].P) : "restored-files.zip",
            Filter = single ? "All files|*.*" : "ZIP archive|*.zip",
        };
        if (ask.ShowDialog(this) != true) return;
        Save.IsEnabled = false;
        var progress = new Progress<long>(n => Note.Text = $"Saving, {Text.Size(n)}");
        await Try(async () =>
        {
            string url;
            if (single) url = $"api/browse/{session}/file?volume={Uri.EscapeDataString(volume)}&path={Uri.EscapeDataString(Full(chosen[0]))}";
            else
            {
                var run = await client.PostAsync<Started>($"api/browse/{session}/archive", new { volume, paths = chosen.Select(Full) }, stop.Token);
                Run r;
                while ((r = await client.GetAsync<Run>($"api/runs/{run.Run}", stop.Token)).Live)
                {
                    Note.Text = $"Collecting files, {Text.Size(r.Stats.Done)}";
                    await Task.Delay(800, stop.Token);
                }
                if (r.Status != "success") throw new BackupException(r.Error);
                url = $"api/runs/{run.Run}/download";
            }
            await client.DownloadAsync(url, ask.FileName, progress, stop.Token);
            Note.Text = $"Saved to {ask.FileName}";
        });
        Save.IsEnabled = Grid.SelectedItems.Count > 0;
    }

    protected override async void OnClosing(CancelEventArgs e)
    {
        base.OnClosing(e);
        await stop.CancelAsync();
        if (client is not null && session.Length > 0)
        {
            try { await client.DeleteAsync($"api/browse/{session}"); } catch (Exception x) when (x is BackupException or ObjectDisposedException) { }
        }
        stop.Dispose();
    }
}
