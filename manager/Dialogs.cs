using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace HookboxManager;

internal static class ElevatedService
{
    private static readonly string[] Accounts = ["NT AUTHORITY\\LocalService", "NT AUTHORITY\\NetworkService", "LocalSystem"];

    public static int Run(Hookbox hookbox, string operation)
    {
        try
        {
            if (operation == "install")
            {
                var credentials = ChooseAccount();
                if (credentials is null) return 1;
                var text = hookbox.Run(credentials, "--service-op", operation).GetAwaiter().GetResult();
                using var output = JsonDocument.Parse(string.IsNullOrWhiteSpace(text) ? "{}" : text);
                if (output.RootElement.TryGetProperty("token", out var value) && value.GetString() is { Length: > 0 } token)
                    ShowToken(token);
                return 0;
            }

            if (operation is not ("start" or "stop" or "restart" or "remove"))
                throw new ArgumentException("Неизвестная операция службы.");
            if (operation == "restart")
            {
                hookbox.Run(null, "--service-op", "stop").GetAwaiter().GetResult();
                operation = "start";
            }
            hookbox.Run(null, "--service-op", operation).GetAwaiter().GetResult();
            return 0;
        }
        catch (Exception error)
        {
            MessageBox.Show(error.GetBaseException().Message, "Служба Hookbox", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 2;
        }
    }

    private static string? ChooseAccount()
    {
        using var dialog = new Form
        {
            Text = "Установка службы Hookbox",
            StartPosition = FormStartPosition.CenterScreen,
            ClientSize = new Size(480, 244),
            FormBorderStyle = FormBorderStyle.FixedDialog,
            MaximizeBox = false,
            MinimizeBox = false,
            AutoScaleMode = AutoScaleMode.Dpi
        };
        var selection = new ComboBox { Left = 18, Top = 39, Width = 444, DropDownStyle = ComboBoxStyle.DropDownList };
        selection.Items.AddRange(["LocalService", "NetworkService", "LocalSystem", "Другой пользователь"]);
        selection.SelectedIndex = 0;
        var account = new TextBox { Left = 18, Top = 94, Width = 444, Enabled = false, PlaceholderText = "ДОМЕН\\пользователь или .\\пользователь" };
        var password = new TextBox { Left = 18, Top = 149, Width = 444, Enabled = false, UseSystemPasswordChar = true };
        var ok = new Button { Left = 240, Top = 199, Width = 116, Height = 29, Text = "Установить" };
        var cancel = new Button { Left = 364, Top = 199, Width = 98, Height = 29, Text = "Отмена", DialogResult = DialogResult.Cancel };
        selection.SelectedIndexChanged += (_, _) =>
        {
            account.Enabled = password.Enabled = selection.SelectedIndex == Accounts.Length;
            if (account.Enabled) account.Focus();
        };
        ok.Click += (_, _) =>
        {
            if (account.Enabled && string.IsNullOrWhiteSpace(account.Text))
            {
                account.Focus();
                return;
            }
            dialog.DialogResult = DialogResult.OK;
        };
        dialog.Controls.AddRange([
            new Label { Left = 18, Top = 16, AutoSize = true, Text = "Запускать службу от имени" }, selection,
            new Label { Left = 18, Top = 71, AutoSize = true, Text = "Учётная запись Windows" }, account,
            new Label { Left = 18, Top = 126, AutoSize = true, Text = "Пароль учётной записи Windows" }, password, ok, cancel
        ]);
        dialog.AcceptButton = ok;
        dialog.CancelButton = cancel;
        if (dialog.ShowDialog() != DialogResult.OK) return null;
        return selection.SelectedIndex == Accounts.Length
            ? JsonSerializer.Serialize(new { account = account.Text.Trim(), password = password.Text })
            : JsonSerializer.Serialize(new { account = Accounts[selection.SelectedIndex], password = "" });
    }

    private static void ShowToken(string token)
    {
        using var dialog = new Form
        {
            Text = "Служба Hookbox установлена", ClientSize = new Size(510, 146),
            StartPosition = FormStartPosition.CenterScreen, FormBorderStyle = FormBorderStyle.FixedDialog,
            MaximizeBox = false, MinimizeBox = false, AutoScaleMode = AutoScaleMode.Dpi
        };
        var text = new TextBox { Left = 16, Top = 58, Width = 478, ReadOnly = true, UseSystemPasswordChar = true, Text = token };
        var copy = new Button { Left = 229, Top = 102, Width = 152, Height = 29, Text = "Скопировать токен" };
        var done = new Button { Left = 389, Top = 102, Width = 105, Height = 29, Text = "Готово", DialogResult = DialogResult.OK };
        copy.Click += (_, _) =>
        {
            try { Clipboard.SetText(token); copy.Text = "Скопировано"; }
            catch (Exception error)
            {
                MessageBox.Show(dialog, error.Message, dialog.Text);
                text.UseSystemPasswordChar = false;
                text.SelectAll();
            }
        };
        dialog.Controls.AddRange([
            new Label { Left = 16, Top = 16, Width = 478, Height = 39, Text = "Скопируй токен администратора. Он понадобится для входа в панель службы." },
            text, copy, done
        ]);
        dialog.AcceptButton = done;
        dialog.ShowDialog();
    }
}

internal sealed class ConfigEditor : Form
{
    private readonly TextBox source = new()
    {
        Dock = DockStyle.Fill, Multiline = true, AcceptsReturn = true, AcceptsTab = true,
        ScrollBars = ScrollBars.Both, WordWrap = false, MaxLength = 0, Font = new Font("Consolas", 11)
    };
    private readonly Label message = new() { AutoSize = true, Anchor = AnchorStyles.Left };
    private readonly Button save = new() { Text = "Сохранить", AutoSize = true, Enabled = false };
    private readonly bool running;
    private readonly Hookbox hookbox;
    private string? loaded;
    private bool saving;
    private string? digest;

    public ConfigEditor(Hookbox hookbox, bool running)
    {
        this.hookbox = hookbox;
        this.running = running;
        Text = "YAML · " + hookbox.Config;
        MinimumSize = new Size(570, 360);
        Size = new Size(790, 580);
        StartPosition = FormStartPosition.CenterParent;
        source.ReadOnly = true;
        var actions = new FlowLayoutPanel { Dock = DockStyle.Bottom, AutoSize = true, FlowDirection = FlowDirection.RightToLeft, Padding = new Padding(6) };
        var close = new Button { Text = "Закрыть", AutoSize = true, DialogResult = DialogResult.Cancel };
        actions.Controls.AddRange([close, save, message]);
        Controls.Add(source);
        Controls.Add(actions);
        CancelButton = close;
        save.Click += async (_, _) => await SaveYaml();
        Shown += async (_, _) => await LoadYaml();
        FormClosing += (_, e) =>
        {
            if (saving) e.Cancel = true;
            else if (!running && loaded is not null && loaded != source.Text)
                e.Cancel = MessageBox.Show(this, "Закрыть редактор без сохранения?", "Конфигурация Hookbox",
                    MessageBoxButtons.OKCancel, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.OK;
        };
    }

    private async Task LoadYaml()
    {
        try
        {
            var yaml = await hookbox.Run(null, "--desktop-config-read");
            if (IsDisposed) return;
            digest = Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(yaml)));
            loaded = source.Text = yaml;
            source.ReadOnly = running;
            save.Enabled = !running;
            if (running) message.Text = "Для сохранения из этого окна останови Hookbox.";
        }
        catch (Exception error) when (!IsDisposed) { ShowError(error); }
    }

    private async Task SaveYaml()
    {
        if (digest is null || saving) return;
        saving = true;
        save.Enabled = false;
        source.ReadOnly = true;
        try
        {
            var yaml = source.Text;
            await hookbox.Run(JsonSerializer.Serialize(new { sha256 = digest, yaml }), "--desktop-config-write");
            digest = Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(yaml)));
            loaded = yaml;
            message.Text = "Сохранено.";
        }
        catch (Exception error) { ShowError(error); }
        finally
        {
            saving = false;
            source.ReadOnly = false;
            save.Enabled = true;
        }
    }

    private void ShowError(Exception error)
    {
        MessageBox.Show(this, error.GetBaseException().Message, "Конфигурация Hookbox", MessageBoxButtons.OK, MessageBoxIcon.Error);
    }
}
