using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyVersion("0.1.4.0")]
[assembly: AssemblyProduct("StillerBrain Atlas")]
[assembly: AssemblyTitle("星海桌面")]
[assembly: AssemblyCompany("Orbis · StillerBrain")]

internal static class App
{
    internal const string Title = "星海桌面 · Orbis";
    internal static readonly string State = Path.Combine(Environment.GetFolderPath(
        Environment.SpecialFolder.LocalApplicationData), "StillerBrain", "Atlas");
    [STAThread]
    private static void Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try
        {
            bool first;
            using (var signal = new EventWaitHandle(false, EventResetMode.AutoReset,
                        @"Local\StillerBrain.Atlas.0.Main", out first))
            {
                if (!first) { signal.Set(); return; }
                Directory.CreateDirectory(State);
                using (var main = new StarSea(signal)) Application.Run(main);
            }
        }
        catch (Exception)
        {
            MessageBox.Show("请完整解压「星海桌面」文件夹，并确认当前账户可以写入本地应用数据目录。",Title);
        }
    }
}

internal sealed class Layer : Form
{
    protected override bool ShowWithoutActivation { get { return true; } }
    public Layer()
    {
        StartPosition = FormStartPosition.Manual;
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        Bounds = Screen.PrimaryScreen.Bounds;
        BackColor = Color.FromArgb(4, 6, 9);
    }
}

internal sealed class StarSea : Form
{
    private readonly DesktopWallpaper paper = new DesktopWallpaper(App.State);
    private readonly JavaScriptSerializer json = new JavaScriptSerializer();
    private readonly System.Windows.Forms.Timer clock = new System.Windows.Forms.Timer { Interval = 1000 };
    private readonly EventWaitHandle wake;
    private CoreWebView2Environment env;
    private WebView2 view, background;
    private Layer layer;
    private AtlasBridge bridge;
    private bool closing, playing, fullscreen, errorShown;
    private Rectangle beforeFull;
    private FormWindowState beforeState;
    private DateTime lastRefresh = DateTime.MinValue, lightUp;
    private readonly WallpaperCruise cruise = new WallpaperCruise();
    private string latestFrame;
    private const int MaxImageText = 64*1024*1024;

    internal StarSea(EventWaitHandle signal)
    {
        wake = signal;
        Text = App.Title;
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        BackColor = Color.FromArgb(4, 6, 9);
        StartPosition = FormStartPosition.CenterScreen;
        var area = Screen.PrimaryScreen.WorkingArea;
        MinimumSize = new Size(Math.Min(area.Width,720),Math.Min(area.Height,500));
        Size = new Size(Math.Min(area.Width,1320),Math.Min(area.Height,830));
        Shown += Open;
        clock.Tick += Check;
        Activated += (s,e) => { if ((DateTime.UtcNow-lastRefresh).TotalSeconds>15) RefreshSky(); };
    }

    private async void Open(object sender,EventArgs e)
    {
        try
        {
            env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(App.State,"WebView"));
            if (closing) return;
            bridge = new AtlasBridge(reply => Later(() => Send(view,"reply:"+reply)));
            view = NewView(this);
            await LoadScene(view,false);
            if (!closing) clock.Start();
        }
        catch (WebView2RuntimeNotFoundException) { MissingRuntime(); }
        catch (Exception) { SceneError(); }
    }

    private void MissingRuntime()
    {
        if (closing) return;
        if (MessageBox.Show(this,"需要 Microsoft Edge WebView2 运行时。打开微软官网下载页面吗？安装 Evergreen 后再打开星海。",
            App.Title,MessageBoxButtons.YesNo,MessageBoxIcon.Information)==DialogResult.Yes)
        {
            try { Process.Start(new ProcessStartInfo("https://developer.microsoft.com/microsoft-edge/webview2/") { UseShellExecute=true }); }
            catch (Exception) { MessageBox.Show(this,"请在微软官网下载 WebView2 Evergreen 运行时。",App.Title); }
        }
        Close();
    }

    private void SceneError()
    {
        if (closing || errorShown) return;
        errorShown=true;
        StopLayer();
        MessageBox.Show(this,"星海窗口启动或显示中断。请检查是否完整解压，更新 WebView2 运行时和显卡驱动后重新打开。",
            App.Title,MessageBoxButtons.OK,MessageBoxIcon.Information);
        Close();
    }

    private void Later(Action action)
    {
        try { if (!closing && IsHandleCreated) BeginInvoke((Action)(()=>{ if(!closing) action(); })); }
        catch (InvalidOperationException) { }
    }

    private void Send(WebView2 target, string text)
    {
        if (closing || target==null || target.IsDisposed || target.CoreWebView2==null) return;
        try { target.CoreWebView2.PostWebMessageAsString(text); }
        catch (Exception) { if (target == view) Later(SceneError); else Later(()=>FailLayer(target)); }
    }

    private static WebView2 NewView(Form form)
    {
        var browser = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = Color.FromArgb(4,6,9) };
        form.Controls.Add(browser);
        return browser;
    }

    private async Task LoadScene(WebView2 browser,bool isLayer)
    {
        string document = isLayer ? "wall.html" : "sky.html";
        string url = "https://atlas.orbis.invalid/" + document;
        var options = env.CreateCoreWebView2ControllerOptions();
        options.IsInPrivateModeEnabled = true;
        await browser.EnsureCoreWebView2Async(env,options);
        if (closing || browser.IsDisposed) return;
        browser.AllowExternalDrop = false;
        var core = browser.CoreWebView2;
        var settings = core.Settings;
        settings.AreDevToolsEnabled = false;
        settings.AreHostObjectsAllowed = false;
        settings.IsGeneralAutofillEnabled = false;
        settings.IsPasswordAutosaveEnabled = false;
        settings.AreDefaultContextMenusEnabled = false;
        settings.AreBrowserAcceleratorKeysEnabled = false;
        settings.IsZoomControlEnabled = false;
        settings.IsStatusBarEnabled = false;
        settings.IsWebMessageEnabled = true;
        if (isLayer) core.IsMuted=true;
        core.PermissionRequested += (s,e) => e.State = CoreWebView2PermissionState.Deny;
        core.NewWindowRequested += (s,e)=> e.Handled = true;
        core.DownloadStarting += (s,e)=> e.Cancel = true;
        core.NavigationStarting += (s,e) => { if (e.Uri != url || e.IsRedirected) e.Cancel = true; };
        core.FrameNavigationStarting += (s,e) => e.Cancel = true;
        core.AddWebResourceRequestedFilter("*",CoreWebView2WebResourceContext.All);
        core.WebResourceRequested += (s,e) =>
        {
            if (e.Request.Uri == url && e.Request.Method == "GET" && e.ResourceContext == CoreWebView2WebResourceContext.Document)
            {
                var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(document);
                e.Response=env.CreateWebResourceResponse(stream,200,"OK",
                    "Content-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff");
            }
            else if (!e.Request.Uri.StartsWith("data:",StringComparison.Ordinal) && !e.Request.Uri.StartsWith("blob:",StringComparison.Ordinal))
                e.Response=env.CreateWebResourceResponse(null,403,"Forbidden","");
        };
        core.NavigationCompleted += (s,e)=>{ if (!e.IsSuccess && e.WebErrorStatus!=CoreWebView2WebErrorStatus.OperationCanceled) Later(()=>ViewFailure(browser)); };
        core.ProcessFailed += (s,e)=>{
            if (e.ProcessFailedKind==CoreWebView2ProcessFailedKind.BrowserProcessExited ||
                e.ProcessFailedKind==CoreWebView2ProcessFailedKind.RenderProcessExited) Later(()=>ViewFailure(browser));
        };
        core.WebMessageReceived += (s,e)=>{
            if(closing || e.Source!=url || core.Source!=url) return;
            string wire;
            try { wire=e.TryGetWebMessageAsString(); } catch (Exception) { return; }
            if(wire==null || wire.Length>MaxImageText) return;
            Later(()=>Incoming(browser,wire));
        };
        if (!isLayer)
            core.ContainsFullScreenElementChanged += (s,e)=> { bool full=core.ContainsFullScreenElement; Later(()=>Full(full)); };
        core.Navigate(url);
    }

    private void Full(bool on)
    {
        if (fullscreen==on) return;
        fullscreen=on;
        if (on)
        {
            var screen=Screen.FromControl(this);
            beforeState=WindowState;
            beforeFull=beforeState==FormWindowState.Normal?Bounds:RestoreBounds;
            WindowState=FormWindowState.Normal;
            FormBorderStyle=FormBorderStyle.None;
            Bounds=screen.Bounds;
        }
        else
        {
            FormBorderStyle=FormBorderStyle.Sizable;
            Bounds=beforeFull;
            WindowState=beforeState;
        }
    }

    private void ViewFailure(WebView2 which)
    {
        if (view==which) SceneError();
        else FailLayer(which);
    }

    private void Incoming(WebView2 from,string wire)
    {
        if (from==background)
        {
            if (wire=="wall:failed") FailLayer(from);
            else if(wire=="wall:ready")
            {
                playing=true;
                if (latestFrame!=null) ShowFrame();
                Status();
            }
            else if (playing && wire.StartsWith("wall:line:",StringComparison.Ordinal) && wire.Length<=2058)
            {
                SendIdle();
                string request=cruise.Request(wire.Substring(10));
                if (request!=null) Send(view,"request:"+request);
            }
            return;
        }
        if (from!=view) return;
        if (wire.StartsWith("st:",StringComparison.Ordinal))
        {
            // Line queries during a cruise can arrive every few seconds.
            // Only RefreshSky advances the catalogue refresh clock.
            bridge.Request(wire.Substring(3));
        }
        else if (wire.StartsWith("png:",StringComparison.Ordinal)) SaveImage(wire.Substring(4));
        else if (wire.StartsWith("paper:",StringComparison.Ordinal)) Paper(wire.Substring(6));
    }

    private void SaveImage(string text)
    {
        try
        {
            var bytes=Convert.FromBase64String(text);
            if (bytes.Length<32 || BitConverter.ToUInt64(bytes,0)!=0x0A1A0A0D474E5089UL) throw new InvalidDataException();
            using(var pick=new SaveFileDialog {
                Title="保存星海画面", Filter="PNG 图片|*.png", DefaultExt="png", AddExtension=true, RestoreDirectory=true,
                FileName="星海漫游 "+DateTime.Now.ToString("yyyy-MM-dd HH-mm-ss")+".png", OverwritePrompt=true })
                if(pick.ShowDialog(this)==DialogResult.OK)
                {
                    if(!string.Equals(Path.GetExtension(pick.FileName),".png",StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException();
                    File.WriteAllBytes(pick.FileName,bytes);
                }
        }
        catch(Exception) { MessageBox.Show(this,"请换个位置保存 PNG 图片。",App.Title); }
    }

    private void Status(string note="")
    {
        var size=Screen.PrimaryScreen?.Bounds ?? new Rectangle(0,0,16,9);
        Send(view,"wall:"+json.Serialize(new{
            active=layer!=null, playing=playing, mode="ready", ratio=(double)size.Width/size.Height,
            @static=layer==null, restore=layer==null && paper.CanRestore, note=note
        }));
    }

    private void SendIdle()
    {
        if (!playing || !cruise.PollIdle) return;
        int seconds=WallpaperCruise.InputSeconds();
        cruise.IdleSeconds(seconds);
        Send(background,"idle:"+json.Serialize(seconds));
    }

    private void ShowFrame()
    {
        Send(background,"frame:"+latestFrame);
        SendIdle();
    }

    private async void Paper(string command)
    {
        try
        {
            if(command=="state") Status();
            else if(command=="start" && layer==null)
            {
                var form=new Layer();
                layer=form; playing=false; latestFrame=null;
                lightUp=DateTime.UtcNow;
                background=NewView(form);
                var target=background;
                paper.Attach(form);
                Status();
                try { await LoadScene(target,true); }
                catch(Exception) { if (!closing && target==background) FailLayer(target); }
            }
            else if(command=="stop") { StopLayer(); Status("动态壁纸已停止。"); }
            else if(command.StartsWith("sky:",StringComparison.Ordinal) && layer!=null)
            {
                if(command.Length>8000000) throw new ArgumentException();
                latestFrame=cruise.Frame(command.Substring(4));
                if(playing) ShowFrame();
            }
            else if(command.StartsWith("caption:",StringComparison.Ordinal) && playing && command.Length<=2056)
            {
                SendIdle();
                string line=cruise.Caption(command.Substring(8));
                if(line!=null) Send(background,"caption:"+line);
            }
            else if(command.StartsWith("jpeg:",StringComparison.Ordinal) && layer==null)
            {
                paper.SetStill(Convert.FromBase64String(command.Substring(5)));
                Status("主屏已换成星海，关闭应用后仍会保留。");
            }
            else if(command=="restore" && layer==null) { paper.Restore(); Status("原壁纸已恢复。"); }
        }
        catch(Exception ex)
        {
            if(command=="start" || command.StartsWith("sky:",StringComparison.Ordinal)) StopLayer();
            Status(ex is InvalidOperationException ? ex.Message : "这次没有设置成功，请检查桌面环境再试。");
        }
    }

    private void FailLayer(WebView2 target)
    {
        if(target==null || target!=background) return;
        StopLayer();
        Status("动态壁纸已停止。请确认桌面和显卡状态后重新开启。");
    }

    private void StopLayer()
    {
        var old=layer;
        layer=null; background=null; latestFrame=null; playing=false;
        cruise.Reset();
        paper.Detach();
        if(old!=null && !old.IsDisposed) { old.Close(); old.Dispose(); }
    }

    private void RefreshSky()
    {
        if (WindowState!=FormWindowState.Minimized || layer!=null)
        {
            lastRefresh=DateTime.UtcNow;
            Send(view,"refresh:");
        }
    }

    private void Check(object sender,EventArgs e)
    {
        if (wake.WaitOne(0))
        {
            if (WindowState==FormWindowState.Minimized) WindowState=FormWindowState.Normal;
            Activate();
        }
        if (layer!=null && (!paper.IsAttached || (!playing && (DateTime.UtcNow-lightUp).TotalSeconds>35))) FailLayer(background);
        SendIdle();
        if ((DateTime.UtcNow-lastRefresh).TotalSeconds>=60) RefreshSky();
    }

    protected override void OnFormClosed(FormClosedEventArgs e)
    {
        closing=true;
        clock.Dispose();
        StopLayer();
        paper.Dispose();
        if(bridge!=null) bridge.Dispose();
        base.OnFormClosed(e);
    }
}
