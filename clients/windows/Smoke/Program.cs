// Exercises the Windows app's client library against a live server.
// Usage: VmBackup.Smoke https://host:port user password code
using VmBackup;

var url = new Uri(args[0]);
int failed = 0;
void Check(string name, bool ok) { Console.WriteLine($"{(ok ? "ok  " : "FAIL")} {name}"); failed += ok ? 0 : 1; }

Check("unsafe names are cleaned", Text.SafeFileName("a/b:c?.txt") == "a_b_c_.txt" && Text.SafeFileName("con.txt") == "_con.txt" && Text.SafeFileName("..") == "_");
string pin = await BackupClient.ReadFingerprintAsync(url);
Check("fingerprint is read", pin.Length == 64);

using (var wrong = new BackupClient(url, new string('0', 64)))
{
    try { await wrong.SignInAsync(args[1], args[2], args[3]); Check("a wrong certificate is refused", false); }
    catch (BackupException e) { Check("a wrong certificate is refused", e.Message.Contains("not the one you trusted", StringComparison.Ordinal)); }
}
try { using var plain = new BackupClient(new Uri("http://localhost"), pin); Check("http is refused", false); }
catch (BackupException) { Check("http is refused", true); }

using var c = new BackupClient(url, pin);
try { await c.GetAsync<List<Job>>("api/jobs"); Check("sign-in is needed", false); }
catch (BackupException e) { Check("sign-in is needed", e.Code == "signed_out"); }
await c.SignInAsync(args[1], args[2], args[3]);
var me = await c.GetAsync<Me>("api/me");
Check("signed in", me.Name == args[1]);
var vms = await c.GetAsync<List<Vm>>("api/vms");
var jobs = await c.GetAsync<List<Job>>("api/jobs");
var points = await c.GetAsync<List<Point>>("api/points");
Check($"lists: {vms.Count} VMs, {jobs.Count} jobs, {points.Count} restore points", vms.Count > 0 && jobs.Count > 0 && points.Count > 0);
Check("fields are filled", points[0].Id.Length > 0 && points[0].VmKey.Length > 0 && points.First(p => p.Kind == "image").Disks[0].Capacity > 0 && vms[0].Key.Length > 0);
var t = await c.GetAsync<Targets>($"api/vcenters/{vms[0].Vcenter}/targets");
Check("restore targets", t.Hosts.Count > 0 && t.Datastores[0].Free > 0);
var run = await c.PostAsync<Started>($"api/jobs/{jobs[0].Id}/run");
Run r;
do { await Task.Delay(300); r = await c.GetAsync<Run>($"api/runs/{run.Run}"); } while (r.Live);
Check($"job ran: {r.State}", r.Status is "success" or "warning" && r.Log?.Count > 0 && r.Stats.Items.Count > 0);
var image = (await c.GetAsync<List<Point>>("api/points")).First(p => p.Kind == "image");
var o = await c.PostAsync<Origin>("api/points/origin", new { repo = image.Repo, vm_key = image.VmKey, point = image.Id });
Check("what a restore starts from", o.Exists && o.Name.Length > 0 && o.Host is not null && o.Nics.Count > 0 && o.Settings.Contains("CPU", StringComparison.Ordinal));
string dir = Directory.CreateTempSubdirectory().FullName, program = Path.Combine(dir, "app.exe");
await File.WriteAllTextAsync(program, "old");
Check("no update for a newer app", await SelfUpdate.FindAsync(c, new Version(999, 0, 0)) is null);
if (await SelfUpdate.FindAsync(c, new Version(0, 0, 1, 0)) is { } release)
{
    try { await SelfUpdate.InstallAsync(c, release with { Sha256 = new string('0', 64) }, program); Check("a damaged update is refused", false); }
    catch (BackupException) { Check("a damaged update is refused", await File.ReadAllTextAsync(program) == "old"); }
    await SelfUpdate.InstallAsync(c, release, program);
    Check("the app updates itself", new FileInfo(program).Length == release.Size && await File.ReadAllTextAsync(program + ".old") == "old");
    await SelfUpdate.CleanUpAsync(program);
    Check("nothing is left behind", Directory.GetFiles(dir).Length == 1);
}
else Check("the server offers the app", false);
await c.SignOutAsync();
try { await c.GetAsync<List<Job>>("api/jobs"); Check("signed out", false); }
catch (BackupException) { Check("signed out", true); }
return failed;
