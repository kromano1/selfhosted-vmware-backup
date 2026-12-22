using System.IO;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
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
            string dir = e.Args.SkipWhile(a => a != "--self-test").Skip(1).FirstOrDefault() ?? Path.GetTempPath();
            Directory.CreateDirectory(dir);
            ShutdownMode = ShutdownMode.OnExplicitShutdown;
            foreach (var w in new Window[] { new SignInWindow(), new MainWindow().WithSample(), new RestoreWindow().WithSample(), new FilesWindow().WithSample() })
            {
                w.Show();
                w.UpdateLayout();
                Dispatcher.Invoke(() => { }, DispatcherPriority.ApplicationIdle);
                Picture(w, Path.Combine(dir, w.GetType().Name + ".png"));
                w.Close();
            }
            // Replace the program while it runs, as an update does.
            if (Environment.ProcessPath is { } me)
            {
                File.Copy(me, me + ".new", true);
                SelfUpdate.Swap(me + ".new", me);
                if (!File.Exists(me) || !File.Exists(me + ".old")) throw new InvalidOperationException("The program could not replace itself");
            }
            Shutdown(0);
            return;
        }
        if (Environment.ProcessPath is { } program) _ = SelfUpdate.CleanUpAsync(program);
        MainWindow = new MainWindow();
        MainWindow.Show();
        ((MainWindow)MainWindow).SignIn();
    }

    private static void Picture(Window w, string file)
    {
        var body = (FrameworkElement)w.Content;
        var box = new Rect(0, 0, body.ActualWidth + body.Margin.Left + body.Margin.Right, body.ActualHeight + body.Margin.Top + body.Margin.Bottom);
        var area = new DrawingVisual();
        using (var d = area.RenderOpen())
        {
            d.DrawRectangle(w.Background ?? System.Windows.Media.Brushes.White, null, box);
            d.DrawRectangle(new VisualBrush(body), null, new Rect(body.Margin.Left, body.Margin.Top, body.ActualWidth, body.ActualHeight));
        }
        var bmp = new RenderTargetBitmap((int)Math.Ceiling(box.Width), (int)Math.Ceiling(box.Height), 96, 96, PixelFormats.Pbgra32);
        bmp.Render(area);
        var png = new PngBitmapEncoder();
        png.Frames.Add(BitmapFrame.Create(bmp));
        using var f = File.Create(file);
        png.Save(f);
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
