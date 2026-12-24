using System.Windows;

namespace VmBackup.App;

public partial class RestoreWindow : Window
{
    private BackupClient? client;
    private Point? point;
    private Origin? origin;

    public bool OpenFiles { get; private set; }

    public RestoreWindow() => InitializeComponent();

    internal RestoreWindow WithSample()
    {
        point = Sample.Points[0];
        Heading.Text = $"Restore {point.VmName} from {point.Taken}";
        origin = new Origin(1, true, "", [], [], point.VmName, "h", "esxi-01", "d", "vsanDatastore", "Servers",
            [new Nic("Servers", "00:50:56:9a:00:01", "n")], 4, 8192);
        Host.ItemsSource = new List<Named> { new("h", "esxi-01", null) };
        Store.ItemsSource = new List<Named> { new("d", "vsanDatastore", 2_400_000_000_000) };
        Net.ItemsSource = new List<Named> { new("", "No network adapters", null) };
        Host.SelectedIndex = Store.SelectedIndex = Net.SelectedIndex = 0;
        AsInPlace.IsChecked = true;
        AsNew.IsChecked = true;
        return this;
    }

    public async Task LoadAsync(BackupClient c, Point p)
    {
        ArgumentNullException.ThrowIfNull(c);
        ArgumentNullException.ThrowIfNull(p);
        (client, point) = (c, p);
        Heading.Text = $"Restore {p.VmName} from {p.Taken}";
        AsInstant.IsEnabled = AsNew.IsEnabled = AsInPlace.IsEnabled = false;
        if (p.Kind != "image") return;
        try
        {
            origin = await c.PostAsync<Origin>("api/points/origin", new { repo = p.Repo, vm_key = p.VmKey, point = p.Id });
            var t = await c.GetAsync<Targets>($"api/vcenters/{origin.Vcenter}/targets");
            var me = await c.GetAsync<Me>("api/me");
            Host.ItemsSource = t.Hosts;
            Store.ItemsSource = t.Datastores;
            var nets = t.Networks.Prepend(new Named("", "No network adapters", null)).ToList();
            if (origin.Nics.Any(n => n.Id is not null)) nets.Insert(0, new Named(Same, "The same as the original", null));
            Net.ItemsSource = nets;
            Host.SelectedItem = t.Hosts.FirstOrDefault(x => x.Id == origin.Host) ?? (t.Hosts.Count > 0 ? t.Hosts[0] : null);
            Store.SelectedItem = t.Datastores.FirstOrDefault(x => x.Id == origin.Datastore) ?? (t.Datastores.Count > 0 ? t.Datastores[0] : null);
            Net.SelectedIndex = 0;
            Disconnected.IsChecked = origin.Exists;
            CodeRow.Visibility = me.Mfa ? Visibility.Visible : Visibility.Collapsed;
            AsInstant.IsEnabled = AsNew.IsEnabled = AsInPlace.IsEnabled = true;
        }
        catch (BackupException x)
        {
            Problem.Text = $"Only files can be restored now. {x.Message}";  // vCenter is away, and files do not need it
        }
    }

    private const string Same = "=";

    private void OnMode(object sender, RoutedEventArgs e)
    {
        if (Where is null || Go is null || StoreRow is null || point is null) return;
        bool files = AsFiles.IsChecked == true, now = AsInstant.IsChecked == true, back = AsInPlace.IsChecked == true;
        Where.Visibility = files || back ? Visibility.Collapsed : Visibility.Visible;
        InPlace.Visibility = back ? Visibility.Visible : Visibility.Collapsed;
        MoveAfter.Visibility = now ? Visibility.Visible : Visibility.Collapsed;
        StoreRow.Visibility = now && MoveAfter.IsChecked != true ? Visibility.Collapsed : Visibility.Visible;
        if (sender != MoveAfter) NewName.Text = now ? $"{point.VmName}-instant" : origin is { Exists: false } ? point.VmName : $"{point.VmName}-restored";
        Go.Content = files ? "Open files" : now ? "Start VM" : back ? "Restore in place" : "Restore VM";
        Go.IsEnabled = true;
        if (back && origin is not null)
        {
            string no = origin.Blocked.Length > 0 ? $"{origin.Blocked} You can restore it somewhere else."
                : origin.Need.Count > 0 ? "This backup does not say where the VM was, or that place is gone. Use the web console to choose one." : "";
            Go.IsEnabled = no.Length == 0;
            Confirm.Visibility = no.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
            What.Text = no.Length > 0 ? no : origin.Exists
                ? $"The VM shuts down and its disks go back to {point.Taken}. Everything written since then is lost. These settings stay as they are:"
                : $"The VM is no longer in vCenter. It is made again the way it was on {point.Taken}:";
            Kept.Text = no.Length > 0 ? "" : string.Join("\n", [origin.Settings, .. origin.Lost]);
        }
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
            if (origin is null) throw new BackupException("This backup cannot be restored as a VM now");
            int vcenter = origin.Vcenter;
            if (AsInPlace.IsChecked == true)
            {
                await client.PostAsync<Started>("api/restore/in-place", new
                {
                    repo = point.Repo, vm_key = point.VmKey, point = point.Id, vcenter, power_on = PowerOn.IsChecked == true,
                    disconnect_nics = Unplugged.IsChecked == true,
                    proof = new { password = Password.Password, code = Code.Text.Trim() },
                });
                DialogResult = true;
                return;
            }
            string? net = (Net.SelectedItem as Named)?.Id is { Length: > 0 } n ? n : null;
            bool same = net == Same;
            var networks = same ? origin.Nics.Select((x, i) => (Key: $"{i}", x.Id)).ToDictionary(x => x.Key, x => x.Id) : null;
            if (same) net = origin.Nics.First(x => x.Id is not null).Id;
            string host = (Host.SelectedItem as Named)?.Id ?? throw new BackupException("Choose a host");
            bool connect = Disconnected.IsChecked != true && net is not null;
            string name = NewName.Text.Trim();
            if (AsInstant.IsChecked == true)
                await client.PostAsync<Started>("api/instant", new
                {
                    repo = point.Repo, vm_key = point.VmKey, point = point.Id, vcenter, name, host, network = net, connect_nics = connect,
                    move_to = MoveAfter.IsChecked == true ? (Store.SelectedItem as Named)?.Id : null,
                });
            else
                await client.PostAsync<Started>("api/restore/vm", new
                {
                    repo = point.Repo, vm_key = point.VmKey, point = point.Id, vcenter, name, host, network = net, networks, connect_nics = connect,
                    datastore = (Store.SelectedItem as Named)?.Id ?? throw new BackupException("Choose a datastore"),
                });
            DialogResult = true;
        }
        catch (BackupException x) { Problem.Text = x.Message; }
        finally
        {
            Go.IsEnabled = true;
            Code.Clear();  // a code works only once
        }
    }
}
