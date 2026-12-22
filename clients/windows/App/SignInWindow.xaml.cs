using System.Net.Sockets;
using System.Windows;

namespace VmBackup.App;

public partial class SignInWindow : Window
{
    private Settings settings = Settings.Load();

    public BackupClient? Client { get; private set; }
    public Me? Me { get; private set; }

    public SignInWindow()
    {
        InitializeComponent();
        Server.Text = settings.Server.Length > 0 ? settings.Server : "https://";
        User.Text = settings.User;
        Loaded += (_, _) => (settings.User.Length > 0 ? (UIElement)Password : Server).Focus();
    }

    private async void OnSignIn(object sender, RoutedEventArgs e)
    {
        Problem.Text = "";
        Go.IsEnabled = false;
        BackupClient? c = null;
        try
        {
            string text = Server.Text.Trim().TrimEnd('/');
            if (!text.Contains("://", StringComparison.Ordinal)) text = "https://" + text;
            if (!Uri.TryCreate(text, UriKind.Absolute, out var url) || url.Scheme != Uri.UriSchemeHttps)
                throw new BackupException("Enter an address such as https://backup:8443");
            if (url.IsDefaultPort && !text.EndsWith(":443", StringComparison.Ordinal)) url = new UriBuilder(url) { Port = 8443 }.Uri;
            string server = url.GetLeftPart(UriPartial.Authority);
            string pin = settings.Server == server ? settings.Fingerprint : "";
            if (pin.Length == 0)
            {
                pin = await BackupClient.ReadFingerprintAsync(url);
                string shown = string.Join(' ', pin.Chunk(8).Select(x => new string(x)));
                var answer = System.Windows.MessageBox.Show(this,
                    $"This is the first connection to {url.Host}. Its certificate fingerprint is:\n\n{shown}\n\n" +
                    "Compare it with the one in the server's log, or in the web console under Settings, General. Do they match?",
                    "Check the server", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No);
                if (answer != MessageBoxResult.Yes) return;
            }
            c = new BackupClient(url, pin);
            await c.SignInAsync(User.Text.Trim(), Password.Password, Code.Text.Trim());
            var me = await c.GetAsync<Me>("api/me");
            if (me.NeedMfa || me.MustChange)
                throw new BackupException("Finish setting up this account in the web console first.");
            settings = new Settings(server, pin, User.Text.Trim());
            settings.Save();
            (Client, Me, c) = (c, me, null);
            DialogResult = true;
        }
        catch (BackupException x)
        {
            Problem.Text = x.Message;
            if (x.Code == "need_code") Code.Focus();
        }
        catch (SocketException x) { Problem.Text = $"Cannot reach the server: {x.Message}"; }
        finally
        {
            c?.Dispose();
            Go.IsEnabled = true;
        }
    }
}
