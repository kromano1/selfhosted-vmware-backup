using System.Windows;

namespace VmBackup.App;

public partial class RestoreWindow : Window
{
    private BackupClient? client;
    private Point? point;
    private int vcenter;

    public bool OpenFiles { get; private set; }

    public RestoreWindow() => InitializeComponent();

    internal RestoreWindow WithSample()
    {
        point = Sample.Points[0];
        Heading.Text = $"Restore {point.VmName} from {point.Taken}";
        Host.ItemsSource = new List<Named> { new("h", "esxi-01", null) };
        Store.ItemsSource = new List<Named> { new("d", "vsanDatastore", 2_400_000_000_000) };
        Net.ItemsSource = new List<Named> { new("", "No network adapters", null) };
        Host.SelectedIndex = Store.SelectedIndex = Net.SelectedIndex = 0;
        AsNew.IsChecked = true;
        return this;
    }

    public async Task LoadAsync(BackupClient c, Point p)
    {
        ArgumentNullException.ThrowIfNull(c);
        ArgumentNullException.ThrowIfNull(p);
        (client, point) = (c, p);
        Heading.Text = $"Restore {p.VmName} from {p.Taken}";
        AsInstant.IsEnabled = AsNew.IsEnabled = p.Kind == "image";
        if (p.Kind != "image") return;
        var vcs = await c.GetAsync<List<VCenter>>("api/vcenters");
        if (vcs.Count == 0) return;
        vcenter = vcs[0].Id;
        var t = await c.GetAsync<Targets>($"api/vcenters/{vcenter}/targets");
        Host.ItemsSource = t.Hosts;
        Store.ItemsSource = t.Datastores;
        Net.ItemsSource = t.Networks.Prepend(new Named("", "No network adapters", null)).ToList();
        Host.SelectedIndex = Store.SelectedIndex = Net.SelectedIndex = 0;
    }

    private void OnMode(object sender, RoutedEventArgs e)
    {
        if (Where is null || Go is null || point is null) return;
        bool files = AsFiles.IsChecked == true, now = AsInstant.IsChecked == true;
        Where.Visibility = files ? Visibility.Collapsed : Visibility.Visible;
        StoreRow.Visibility = now ? Visibility.Collapsed : Visibility.Visible;
        NewName.Text = $"{point.VmName}-{(now ? "instant" : "restored")}";
        Go.Content = files ? "Open files" : now ? "Start VM" : "Restore VM";
    }

    private async void OnGo(object sender, RoutedEventArgs e)
    {
        if (client is null || point is null) return;
        if (AsFiles.IsChecked == true)
        {
            (OpenFiles, DialogResult) = (true, true);
            return;
        }
        Go.IsEnabled = false;
        Problem.Text = "";
        try
        {
            string? net = (Net.SelectedItem as Named)?.Id is { Length: > 0 } n ? n : null;
            string host = (Host.SelectedItem as Named)?.Id ?? throw new BackupException("Choose a host");
            bool connect = Connect.IsChecked == true && net is not null;
            string name = NewName.Text.Trim();
            if (AsInstant.IsChecked == true)
                await client.PostAsync<Started>("api/instant", new
                {
                    repo = point.Repo, vm_key = point.VmKey, point = point.Id, vcenter, name, host, network = net, connect_nics = connect,
                });
            else
                await client.PostAsync<Started>("api/restore/vm", new
                {
                    repo = point.Repo, vm_key = point.VmKey, point = point.Id, vcenter, name, host, network = net, connect_nics = connect,
                    datastore = (Store.SelectedItem as Named)?.Id ?? throw new BackupException("Choose a datastore"),
                });
            DialogResult = true;
        }
        catch (BackupException x) { Problem.Text = x.Message; }
        finally { Go.IsEnabled = true; }
    }
}
