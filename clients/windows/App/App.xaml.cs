using System.Windows;
using System.Windows.Threading;

namespace VmBackup.App;

public partial class App : System.Windows.Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        DispatcherUnhandledException += OnError;
        // Used by the build to prove that every window can be created.
        if (e.Args.Contains("--self-test"))
        {
            foreach (var w in new Window[] { new SignInWindow(), new MainWindow(), new RestoreWindow(), new FilesWindow() })
            {
                w.Show();
                w.UpdateLayout();
                w.Close();
            }
            Shutdown(0);
            return;
        }
        MainWindow = new MainWindow();
        MainWindow.Show();
        ((MainWindow)MainWindow).SignIn();
    }

    private void OnError(object sender, DispatcherUnhandledExceptionEventArgs e)
    {
        if (Environment.GetCommandLineArgs().Contains("--self-test"))
        {
            Console.Error.WriteLine(e.Exception);
            Environment.Exit(1);
        }
        System.Windows.MessageBox.Show(e.Exception.Message, "VMware Backup", MessageBoxButton.OK, MessageBoxImage.Warning);
        e.Handled = true;
    }
}
