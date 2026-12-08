using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace HookboxManager;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        if (args is ["--verify-runtime"])
        {
            _ = typeof(Form).Assembly.GetName();
            _ = typeof(CoreWebView2Environment).Assembly.GetName();
            _ = typeof(WebView2).Assembly.GetName();
            Console.WriteLine(System.Runtime.InteropServices.RuntimeEnvironment.GetRuntimeDirectory());
            return 0;
        }

        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try
        {
            var options = new Dictionary<string, string>(StringComparer.Ordinal);
            for (int i = 0; i + 1 < args.Length; i += 2)
                options.Add(args[i], args[i + 1]);
            if (args.Length != 2 * options.Count || options.Keys.Any(key => key is not ("--host" or "--config" or "--elevated")) ||
                !options.TryGetValue("--host", out var executable) || !Path.IsPathFullyQualified(executable) ||
                !options.TryGetValue("--config", out var config) || !Path.IsPathFullyQualified(config))
                throw new ArgumentException("Открой hookbox.exe для запуска Hookbox.");

            var hookbox = new Hookbox(executable, config);
            if (options.TryGetValue("--elevated", out var operation))
                return ElevatedService.Run(hookbox, operation);
            using var icon = Icon.ExtractAssociatedIcon(executable);
            using var manager = new Manager(hookbox) { Icon = icon };
            Application.Run(manager);
            return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show(error.GetBaseException().Message, "Hookbox", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 2;
        }
    }
}

internal sealed record DesktopStatus(
    [property: JsonPropertyName("installed")] bool Installed,
    [property: JsonPropertyName("state")] string State,
    [property: JsonPropertyName("panel_url")] string? Panel,
    [property: JsonPropertyName("config_path")] string? Config,
    [property: JsonPropertyName("pid")] uint PID);

internal sealed record LocalStatus(
    [property: JsonPropertyName("panel_url")] string Panel,
    [property: JsonPropertyName("token")] string? Token);

internal sealed class Hookbox(string executable, string config)
{
    public string Config { get; set; } = config;

    private ProcessStartInfo Command(params string[] args)
    {
        var command = new ProcessStartInfo(executable) { WorkingDirectory = Path.GetDirectoryName(executable)! };
        foreach (var argument in args)
            command.ArgumentList.Add(argument);
        command.ArgumentList.Add("--config");
        command.ArgumentList.Add(Config);
        return command;
    }

    private Process Start(params string[] args)
    {
        var command = Command(args);
        command.UseShellExecute = false;
        command.CreateNoWindow = true;
        command.RedirectStandardOutput = command.RedirectStandardError = command.RedirectStandardInput = true;
        command.StandardOutputEncoding = command.StandardErrorEncoding = command.StandardInputEncoding = new UTF8Encoding(false);
        return Process.Start(command) ?? throw new InvalidOperationException("Не удалось запустить Hookbox.");
    }

    public async Task<string> Run(string? input, params string[] args)
    {
        using var process = Start(args);
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(75));
        using var output = new MemoryStream();
        var stdout = process.StandardOutput.BaseStream.CopyToAsync(output, timeout.Token);
        var stderr = process.StandardError.ReadToEndAsync(timeout.Token);
        try
        {
            if (input is not null)
                await process.StandardInput.WriteLineAsync(input.AsMemory(), timeout.Token).ConfigureAwait(false);
            process.StandardInput.Close();
            await process.WaitForExitAsync(timeout.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            if (!process.HasExited) process.Kill();
            throw new TimeoutException("Hookbox не завершил операцию за 75 секунд.");
        }
        if (process.ExitCode != 0)
            throw new InvalidOperationException((await stderr.ConfigureAwait(false)).Trim() is { Length: > 0 } message
                ? message : $"Hookbox завершился с кодом {process.ExitCode}.");
        await stdout.ConfigureAwait(false);
        return Encoding.UTF8.GetString(output.GetBuffer(), 0, checked((int)output.Length));
    }

    public async Task<DesktopStatus> Status() =>
        JsonSerializer.Deserialize<DesktopStatus>(await Run(null, "--desktop-status")) ??
        throw new InvalidOperationException("Hookbox не вернул статус.");

    public Process StartLocal() => Start("--desktop-local");

    public async Task<bool> Elevate(string operation)
    {
        var command = Command("--desktop-elevated", operation);
        command.UseShellExecute = true;
        command.Verb = "runas";
        try
        {
            using var process = Process.Start(command) ?? throw new InvalidOperationException("Не удалось открыть окно администратора.");
            await process.WaitForExitAsync();
            return process.ExitCode == 0;
        }
        catch (System.ComponentModel.Win32Exception error) when (error.NativeErrorCode == 1223)
        {
            return false;
        }
    }
}

internal sealed class Manager : Form
{
    private readonly Hookbox hookbox;
    private readonly string selectedConfig;
    private readonly WebView2 view = new() { Dock = DockStyle.Fill, Visible = false };
    private readonly Panel offline = new() { Dock = DockStyle.Fill, BackColor = SystemColors.Window };
    private readonly Label summary = new() { AutoSize = true, Font = new Font("Segoe UI", 19), Margin = Padding.Empty };
    private readonly Label details = new() { AutoSize = true, MaximumSize = new Size(620, 0), Margin = new Padding(0, 7, 0, 16) };
    private readonly Button primary = new() { AutoSize = true };
    private readonly Button edit = new() { AutoSize = true, Text = "Редактировать YAML…" };
    private readonly ToolStripMenuItem mode = new("Запуск");
    private readonly ToolStripMenuItem launch = new("Запустить");
    private readonly ToolStripMenuItem stop = new("Остановить");
    private readonly ToolStripMenuItem restart = new("Перезапустить");
    private readonly ToolStripMenuItem install = new("Установить службу…");
    private readonly ToolStripMenuItem remove = new("Удалить службу…");
    private readonly ToolStripMenuItem yaml = new("Редактировать YAML…");
    private readonly ToolStripMenuItem statusLabel = new() { Enabled = false, Alignment = ToolStripItemAlignment.Right };
    private readonly System.Windows.Forms.Timer poll = new() { Interval = 2000 };
    private DesktopStatus? status;
    private Process? worker;
    private Task? workerErrorDrain;
    private string? workerError;
    private Uri? endpoint;
    private string? token;
    private string? failure;
    private bool operating;
    private bool checking;
    private bool closeRequested;
    private bool closing;
    private bool closeReady;
    private bool unsaved;

    public Manager(Hookbox hookbox)
    {
        this.hookbox = hookbox;
        selectedConfig = hookbox.Config;
        Text = "Hookbox";
        MinimumSize = new Size(760, 520);
        Size = new Size(1120, 800);
        StartPosition = FormStartPosition.CenterScreen;
        var menu = new MenuStrip { BackColor = SystemColors.Window };
        mode.DropDownItems.AddRange([launch, stop, restart, new ToolStripSeparator(), install, remove]);
        var settings = new ToolStripMenuItem("Настройки");
        settings.DropDownItems.AddRange([yaml, new ToolStripMenuItem("Открыть папку", null, (_, _) =>
            OpenConfigFolder()), new ToolStripMenuItem("Обновить панель", null, (_, _) => Navigate())]);
        menu.Items.AddRange([mode, settings, statusLabel]);
        MainMenuStrip = menu;

        var message = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.TopDown, WrapContents = false, Anchor = AnchorStyles.None };
        var actions = new FlowLayoutPanel { AutoSize = true, Margin = Padding.Empty };
        actions.Controls.AddRange([primary, edit]);
        message.Controls.AddRange([summary, details, actions]);
        var center = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 1 };
        center.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        center.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        center.Controls.Add(message);
        offline.Controls.Add(center);
        Controls.Add(view);
        Controls.Add(offline);
        Controls.Add(menu);

        launch.Click += async (_, _) => await Perform(StartCurrent);
        primary.Click += async (_, _) =>
        {
            if (Running) Navigate();
            else await Perform(StartCurrent);
        };
        stop.Click += async (_, _) => { if (ConfirmDiscard()) await Perform(StopCurrent); };
        restart.Click += async (_, _) => { if (ConfirmDiscard()) await Perform(RestartCurrent); };
        install.Click += async (_, _) => await Perform(InstallService);
        remove.Click += async (_, _) => await Perform(RemoveService);
        edit.Click += (_, _) => EditConfig();
        yaml.Click += (_, _) => EditConfig();
        Shown += async (_, _) =>
        {
            await Perform(async () =>
            {
                await ReadStatus();
                if (status?.Installed == false)
                    await StartLocal();
            });
            await InitializeBrowser();
            if (!IsDisposed) poll.Start();
        };
        poll.Tick += async (_, _) => await PollStatus();
        FormClosing += OnClosing;
        FormClosed += (_, _) => poll.Dispose();
        RefreshDisplay();
    }

    private bool LocalRunning => worker is { HasExited: false } && endpoint is not null;
    private bool ServiceRunning => status is { Installed: true, State: "running" };
    private bool Running => LocalRunning || ServiceRunning;
    private bool Transitioning => status?.State is "starting" or "stopping" || worker is { HasExited: false } && endpoint is null;

    private async Task InitializeBrowser()
    {
        try
        {
            if (File.Exists(Path.Combine(AppContext.BaseDirectory, "WebView2Loader.dll")))
                CoreWebView2Environment.SetLoaderDllFolderPath(AppContext.BaseDirectory);
            var profile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Hookbox", "WebView2");
            var env = await CoreWebView2Environment.CreateAsync(userDataFolder: profile);
            if (IsDisposed) return;
            await view.EnsureCoreWebView2Async(env);
            if (IsDisposed) return;
            var browser = view.CoreWebView2;
            browser.Settings.AreHostObjectsAllowed = false;
            browser.Settings.IsWebMessageEnabled = true;
            browser.Settings.IsBuiltInErrorPageEnabled = false;
            browser.Settings.AreDefaultContextMenusEnabled = false;
            browser.NavigationStarting += (_, e) => e.Cancel = !IsPanelOrigin(e.Uri);
            browser.FrameNavigationStarting += (_, e) => e.Cancel = !IsPanelOrigin(e.Uri);
            browser.NewWindowRequested += (_, e) => e.Handled = true;
            browser.WebMessageReceived += (_, e) =>
            {
                if (!IsPanelOrigin(e.Source)) return;
                using var message = JsonDocument.Parse(e.WebMessageAsJson);
                var data = message.RootElement;
                if (data.ValueKind == JsonValueKind.String && data.GetString() == "hookbox.desktop.authenticate" && token is not null)
                    browser.PostWebMessageAsJson(JsonSerializer.Serialize(new { type = "hookbox.desktop.authentication", token }));
                if (data.ValueKind == JsonValueKind.Object && data.TryGetProperty("type", out var type) &&
                    type.ValueKind == JsonValueKind.String && type.GetString() == "hookbox.desktop.unsaved" &&
                    data.TryGetProperty("dirty", out var dirty))
                    unsaved = dirty.ValueKind == JsonValueKind.True;
            };
            browser.NavigationCompleted += (_, e) =>
            {
                if (e.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled) return;
                view.Visible = e.IsSuccess && Running;
                offline.Visible = !view.Visible;
                if (!e.IsSuccess && Running)
                    ShowOffline("Панель недоступна", $"{endpoint?.GetLeftPart(UriPartial.Authority)} · {e.WebErrorStatus}");
            };
            Navigate();
        }
        catch (Exception error) when (!IsDisposed)
        {
            ShowOffline("Не удалось открыть панель", "Требуется Microsoft Edge WebView2 Runtime. " + error.GetBaseException().Message);
        }
    }

    private bool IsPanelOrigin(string source) => endpoint is not null &&
        Uri.TryCreate(source, UriKind.Absolute, out var uri) && uri.UserInfo.Length == 0 &&
        uri.Scheme == endpoint.Scheme && uri.IdnHost == endpoint.IdnHost && uri.Port == endpoint.Port;

    private void Navigate()
    {
        if (Running && endpoint is not null && view.CoreWebView2 is not null)
            view.CoreWebView2.Navigate(endpoint.AbsoluteUri);
    }

    private bool ConfirmDiscard() => !unsaved || MessageBox.Show(this, "В панели есть несохранённые изменения. Продолжить?",
        "Hookbox", MessageBoxButtons.OKCancel, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.OK;

    private void SetEndpoint(string? address, string? adminToken = null)
    {
        Uri? panel = null;
        if (!string.IsNullOrEmpty(address) && (!Uri.TryCreate(address, UriKind.Absolute, out panel) || panel.UserInfo.Length != 0 ||
            !panel.IsLoopback || panel.Scheme is not ("http" or "https")))
            throw new InvalidOperationException("Hookbox вернул недопустимый адрес панели.");
        if (endpoint == panel && token == adminToken) return;
        endpoint = panel;
        token = adminToken;
        unsaved = false;
        view.Visible = false;
        offline.Visible = true;
        Navigate();
    }

    private async Task ReadStatus()
    {
        var previousStatus = status;
        status = await hookbox.Status();
        hookbox.Config = status.Installed && status.Config is not null ? status.Config : selectedConfig;
        if (!LocalRunning && (!ServiceRunning || previousStatus?.State != "running" || status.PID != previousStatus.PID || endpoint is null))
            SetEndpoint(ServiceRunning ? status.Panel : null);
    }

    private async Task PollStatus()
    {
        if (operating || checking || closing) return;
        checking = true;
        try
        {
            if (worker is { HasExited: true })
            {
                if (workerErrorDrain is not null) await workerErrorDrain;
                worker.Dispose();
                worker = null;
                failure = string.IsNullOrWhiteSpace(workerError) ? "Локальный сеанс завершился." : workerError;
                SetEndpoint(null);
            }
            await ReadStatus();
        }
        catch (Exception error)
        {
            failure = error.GetBaseException().Message;
        }
        finally
        {
            checking = false;
            if (!IsDisposed) RefreshDisplay();
        }
    }

    private async Task Perform(Func<Task> action)
    {
        if (operating || checking || closing) return;
        operating = true;
        failure = null;
        RefreshDisplay();
        try { await action(); }
        catch (Exception error)
        {
            failure = error.GetBaseException().Message;
            if (!IsDisposed && Running) MessageBox.Show(this, failure, "Hookbox", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
        finally
        {
            operating = false;
            if (!IsDisposed)
            {
                RefreshDisplay();
                if (closeRequested) Close();
            }
        }
    }

    private void RefreshDisplay()
    {
        var state = status?.Installed == true ? status.State switch
        {
            "running" => "Служба работает",
            "stopped" => "Служба остановлена",
            "starting" => "Служба запускается",
            "stopping" => "Служба останавливается",
            _ => "Служба недоступна"
        } : LocalRunning ? "Локальный сеанс" : "Локальный сеанс остановлен";
        statusLabel.Text = operating ? "Выполняется…" : status is null ? "Проверка состояния…" : state;
        var ready = !operating && !checking && !closing;
        launch.Enabled = ready && !Running && !Transitioning;
        stop.Enabled = restart.Enabled = ready && Running && !Transitioning;
        install.Enabled = ready && status?.Installed == false && !Transitioning;
        remove.Enabled = ready && status?.Installed == true && !Transitioning;
        edit.Enabled = yaml.Enabled = ready;
        primary.Text = Running ? "Обновить панель" : status?.Installed == true ? "Запустить службу" : "Запустить локально";
        primary.Enabled = ready && !Transitioning;
        if (!Running)
            ShowOffline(operating ? "Выполняется…" : state, failure ?? hookbox.Config);
        else if (!view.Visible && failure is not null)
            ShowOffline(state, failure);
        else if (!view.Visible && endpoint is null)
            ShowOffline("Панель недоступна", hookbox.Config);
    }

    private void ShowOffline(string title, string description)
    {
        summary.Text = title;
        details.Text = description;
        view.Visible = false;
        offline.Visible = true;
    }

    private async Task StartCurrent()
    {
        await ReadStatus();
        if (status?.Installed == true)
        {
            if (status.State == "stopped") await ChangeService("start");
        }
        else if (!LocalRunning) await StartLocal();
    }

    private async Task StopCurrent()
    {
        if (worker is not null) await StopLocal();
        else await ChangeService("stop");
    }

    private async Task RestartCurrent()
    {
        if (worker is not null)
        {
            await StopLocal();
            await StartCurrent();
        }
        else await ChangeService("restart");
    }

    private async Task InstallService()
    {
        if (status?.Installed != false) return;
        if (!ConfirmDiscard()) return;
        if (LocalRunning && MessageBox.Show(this, "Для установки службы локальный сеанс будет остановлен. Продолжить?",
            "Установить службу", MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK) return;
        var resume = LocalRunning;
        await StopLocal();
        try { await ChangeService("install"); }
        finally
        {
            if (resume && status?.Installed == false) await StartLocal();
        }
    }

    private async Task RemoveService()
    {
        if (!ConfirmDiscard()) return;
        if (MessageBox.Show(this, "Удалить службу Hookbox?", "Удалить службу",
            MessageBoxButtons.OKCancel, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.OK) return;
        if (await ChangeService("remove") && status?.Installed == false)
            await StartLocal();
    }

    private async Task<bool> ChangeService(string operation)
    {
        var changed = await hookbox.Elevate(operation);
        await ReadStatus();
        return changed;
    }

    private async Task StartLocal()
    {
        if (worker is { HasExited: false }) return;
        worker?.Dispose();
        workerError = null;
        var process = hookbox.StartLocal();
        worker = process;
        workerErrorDrain = DrainErrors(process);
        try
        {
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30));
            var line = await process.StandardOutput.ReadLineAsync(timeout.Token);
            if (string.IsNullOrEmpty(line))
            {
                await workerErrorDrain;
                throw new InvalidOperationException(workerError ?? "Hookbox завершился при запуске.");
            }
            var info = JsonSerializer.Deserialize<LocalStatus>(line) ??
                throw new InvalidOperationException("Hookbox не вернул адрес панели.");
            SetEndpoint(info.Panel, info.Token);
        }
        catch
        {
            await StopLocal();
            throw;
        }
    }

    private async Task DrainErrors(Process process)
    {
        while (await process.StandardError.ReadLineAsync() is { } line)
            if (line.Length > 0) workerError = line.Length > 2000 ? line[..2000] : line;
    }

    private async Task StopLocal()
    {
        if (worker is null) return;
        var process = worker;
        if (!process.HasExited)
        {
            try { process.StandardInput.Close(); } catch (IOException) { }
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(25));
            try { await process.WaitForExitAsync(timeout.Token); }
            catch (OperationCanceledException)
            {
                throw new TimeoutException("Hookbox ещё останавливается. Повтори действие после завершения сеанса.");
            }
        }
        if (workerErrorDrain is not null) await workerErrorDrain;
        worker = null;
        workerErrorDrain = null;
        process.Dispose();
        SetEndpoint(null);
    }

    private void OpenConfigFolder()
    {
        try
        {
            Process.Start(new ProcessStartInfo(Path.GetDirectoryName(hookbox.Config)!) { UseShellExecute = true })?.Dispose();
        }
        catch (Exception error)
        {
            MessageBox.Show(this, error.GetBaseException().Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    private void EditConfig()
    {
        using var editor = new ConfigEditor(hookbox, Running);
        editor.ShowDialog(this);
    }

    private async void OnClosing(object? sender, FormClosingEventArgs e)
    {
        if (closeReady) return;
        e.Cancel = true;
        if (closing) return;
        if (operating)
        {
            closeRequested = true;
            return;
        }
        if (!ConfirmDiscard()) return;
        closing = true;
        poll.Stop();
        try
        {
            await StopLocal();
            closeReady = true;
            // Keep the new close event outside WinForms' current FormClosing call.
            if (IsHandleCreated) BeginInvoke(Close);
        }
        catch (Exception error)
        {
            closing = closeRequested = false;
            MessageBox.Show(this, error.GetBaseException().Message, Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
            poll.Start();
            RefreshDisplay();
        }
    }
}
