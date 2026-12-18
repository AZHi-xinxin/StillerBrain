using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

internal sealed class DesktopWallpaper : IDisposable
{
    private static readonly StringComparer Same = StringComparer.OrdinalIgnoreCase;
    private readonly string folder;
    private readonly Func<IPictures> open;
    private const string Changed = "主屏或壁纸已变更，请重新打开壁纸设置。";

    internal DesktopWallpaper(string stateDir) : this(stateDir, () => new WindowsPictures()) { }

    internal DesktopWallpaper(string stateDir, Func<IPictures> open)
    {
        folder = Path.GetFullPath(Path.Combine(stateDir, "wallpaper"));
        this.open = open;
    }

    internal interface IPictures : IDisposable
    {
        Picture Read();
        void Set(string monitor, string path);
        bool SingleDesktop { get; }
    }

    internal struct Picture
    {
        internal readonly string Monitor, File;
        internal Picture(string monitor, string file) { Monitor = monitor; File = file; }
    }

    internal bool CanRestore
    {
        get
        {
            if (!Directory.Exists(folder)) return false;
            try
            {
                using (var desktop = open())
                    return File.Exists(Previous(desktop.Read()));
            }
            catch (Exception) { return false; }
        }
    }

    // 每张图有独立的恢复记录。更换主屏、虚拟桌面或自行换图后，按实际路径识别。
    private string Previous(Picture current)
    {
        if (!Same.Equals(Path.GetDirectoryName(current.File), folder) ||
            !Same.Equals(Path.GetExtension(current.File), ".jpg") ||
            !Guid.TryParseExact(Path.GetFileNameWithoutExtension(current.File), "N", out _))
            return null;
        var lines = File.ReadAllLines(current.File + ".previous", Encoding.UTF8);
        if (lines.Length != 2 || !Path.IsPathRooted(lines[1]))
            throw new InvalidOperationException("请检查星海的原壁纸记录。");
        return Same.Equals(lines[0], current.Monitor) ? lines[1] : null;
    }

    internal void SetStill(byte[] jpeg)
    {
        const string message = "请重新截取长边不超过 3840 像素的星海画面。";
        if (jpeg == null || jpeg.Length < 16 || jpeg.Length > 32 * 1024 * 1024 ||
            jpeg[0] != 255 || jpeg[1] != 216 || jpeg[jpeg.Length - 2] != 255 || jpeg[jpeg.Length - 1] != 217)
            throw new InvalidOperationException(message);
        try
        {
            using (var stream = new MemoryStream(jpeg, false))
            using (var image = Image.FromStream(stream, false, true))
                if (image.RawFormat.Guid != ImageFormat.Jpeg.Guid || Math.Max(image.Width, image.Height) > 3840)
                    throw new InvalidDataException();
        }
        catch (Exception e) { throw new InvalidOperationException(message, e); }
        Change(jpeg);
    }

    internal void Restore() { Change(null); }

    private static void Save(string path, byte[] data)
    {
        using (var file = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
        {
            file.Write(data, 0, data.Length);
            file.Flush(true);
        }
    }

    private static void Discard(string image)
    {
        try
        {
            File.Delete(image);
            File.Delete(image + ".previous");
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    private void Change(byte[] jpeg)
    {
        string pending = null;
        try
        {
            Directory.CreateDirectory(folder);
            using (File.Open(Path.Combine(folder, "change.lock"), FileMode.OpenOrCreate, FileAccess.Write, FileShare.None))
            using (var desktop = open())
            {
                var before = desktop.Read();
                string previous = Previous(before);
                if (jpeg == null && previous == null) throw new InvalidOperationException(Changed);
                string original = previous ?? before.File;
                if (!File.Exists(original))
                    throw new InvalidOperationException("请先确认原壁纸图片仍在原位置。");

                string next = original;
                if (jpeg != null)
                {
                    next = Path.Combine(folder, Guid.NewGuid().ToString("N") + ".jpg");
                    // 在交给 Windows 前保存图片和最初的壁纸，连续取景始终恢复到同一张原图。
                    Save(next, jpeg);
                    pending = next;
                    Save(next + ".previous", Encoding.UTF8.GetBytes(before.Monitor + "\n" + original));
                }
                var check = desktop.Read();
                if (!Same.Equals(check.Monitor, before.Monitor) || !Same.Equals(check.File, before.File))
                    throw new InvalidOperationException(Changed);
                pending = null; // 系统调用开始后，按实际读回判断图片是否仍在使用。
                desktop.Set(before.Monitor, next);
                var actual = desktop.Read();
                if (!Same.Equals(actual.Monitor, before.Monitor) || !Same.Equals(actual.File, next))
                    throw new InvalidOperationException("请在 Windows「个性化」中确认主屏当前壁纸。");
                // 多显示器或多个虚拟桌面可能继续引用旧图。
                if (previous != null && !Same.Equals(before.File, next) && desktop.SingleDesktop)
                    Discard(before.File);
            }
        }
        catch (InvalidOperationException) { throw; }
        catch (Exception e)
        {
            throw new InvalidOperationException("应用壁纸失败，请检查 Windows 个性化设置和星海目录的写入权限。", e);
        }
        finally { if (pending != null) Discard(pending); }
    }

    private sealed class WindowsPictures : IPictures
    {
        private readonly IDesktopWallpaper api = (IDesktopWallpaper)new WallpaperCom();
        private const string Explorer = @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Explorer";

        public bool SingleDesktop
        {
            get
            {
                try
                {
                    var desktops = Registry.GetValue(Explorer + @"\VirtualDesktops", "VirtualDesktopIDs", null);
                    return (desktops == null || (desktops is byte[] ids && ids.Length == 16)) &&
                        api.GetMonitorDevicePathCount() == 1;
                }
                catch (Exception) { return false; }
            }
        }

        public Picture Read()
        {
            // 幻灯片、聚焦和跨屏是全局设置。只替换单屏图片，保留系统缩放方式。
            const string key = Explorer + @"\Wallpapers";
            const string choose = "请先在 Windows「个性化 → 背景」中选择「图片」，再设置主屏静态壁纸。";
            if (Convert.ToInt32(Registry.GetValue(key, "BackgroundType", 0)) != 0 ||
                (api.GetStatus() & 2) != 0) throw new InvalidOperationException(choose);
            if (api.GetPosition() == 5)
                throw new InvalidOperationException("请先在 Windows 背景设置中将「跨区」改为单屏显示方式。");
            string primary = null;
            uint count = api.GetMonitorDevicePathCount();
            for (uint i = 0; i < count; i++)
            {
                string id = api.GetMonitorDevicePathAt(i);
                int hr = api.GetMonitorRECT(id, out Rect r);
                Marshal.ThrowExceptionForHR(hr);
                // S_FALSE 代表已拔下、仍有图片记录的显示器。主屏左上角是虚拟桌面的原点。
                if (hr != 0 || r.Left != 0 || r.Top != 0 || r.Right <= 0 || r.Bottom <= 0) continue;
                if (primary != null) throw new InvalidOperationException(Changed);
                primary = id;
            }
            if (string.IsNullOrEmpty(primary)) throw new InvalidOperationException(Changed);
            string current = api.GetWallpaper(primary);
            if (string.IsNullOrEmpty(current)) throw new InvalidOperationException(choose);
            string themes = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                @"Microsoft\Windows\Themes");
            if (current.StartsWith(Path.Combine(themes, "Transcoded"), StringComparison.OrdinalIgnoreCase) ||
                current.StartsWith(Path.Combine(themes, "CachedFiles"), StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Windows 当前使用缓存图片，请先在「个性化 → 背景」中选择原图。");
            return new Picture(primary, current);
        }

        public void Set(string monitor, string path) { api.SetWallpaper(monitor, path); }
        public void Dispose() { Marshal.ReleaseComObject(api); }
    }

    [ComImport, Guid("C2CF3110-460E-4FC1-B9D0-8A1C0C9CC4BD")]
    private class WallpaperCom { }

    [ComImport, Guid("B92B56A9-8B55-4E14-9A89-0199BBB6F93B"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IDesktopWallpaper
    {
        void SetWallpaper([MarshalAs(UnmanagedType.LPWStr)] string id, [MarshalAs(UnmanagedType.LPWStr)] string path);
        [return: MarshalAs(UnmanagedType.LPWStr)] string GetWallpaper([MarshalAs(UnmanagedType.LPWStr)] string id);
        [return: MarshalAs(UnmanagedType.LPWStr)] string GetMonitorDevicePathAt(uint index);
        uint GetMonitorDevicePathCount();
        [PreserveSig] int GetMonitorRECT([MarshalAs(UnmanagedType.LPWStr)] string id, out Rect rect);
        void SetBackgroundColor(uint color);
        uint GetBackgroundColor();
        void SetPosition(int position);
        int GetPosition();
        void SetSlideshow(IntPtr items);
        IntPtr GetSlideshow();
        void SetSlideshowOptions(uint options, uint milliseconds);
        void GetSlideshowOptions(out uint options, out uint milliseconds);
        void AdvanceSlideshow([MarshalAs(UnmanagedType.LPWStr)] string id, int direction);
        uint GetStatus();
    }

    // 旧桌面：独立 WorkerW 在图标宿主的下方。新版：图标和 WorkerW 同属 Progman。
    private sealed class Layers
    {
        internal IntPtr Shell, IconHost, Icons, Worker;
        internal uint ProcessId;
        internal bool Raised;
        internal IntPtr Parent { get { return Raised ? Shell : Worker; } }

        internal bool Valid()
        {
            if (ProcessId == 0 || Pid(GetShellWindow()) != ProcessId || Pid(Shell) != ProcessId ||
                Pid(IconHost) != ProcessId || Pid(Icons) != ProcessId || Pid(Worker) != ProcessId ||
                !IsWindowVisible(Parent) || GetParent(Icons) != IconHost) return false;
            return Raised
                ? FindWindowEx(Shell, Icons, "WorkerW", null) == Worker
                : FindWindowEx(IntPtr.Zero, IconHost, "WorkerW", null) == Worker;
        }

        internal static Layers Find()
        {
            var shell = FindWindowEx(IntPtr.Zero, IntPtr.Zero, "Progman", null);
            uint pid = Pid(GetShellWindow());
            if (pid == 0 || Pid(shell) != pid) throw new InvalidOperationException(HostError);
            if (SendMessageTimeout(shell, 0x052C, (IntPtr)13, (IntPtr)1, 0x0003, 1000, out _) == IntPtr.Zero)
                throw new InvalidOperationException(HostError);
            var layout = new Layers { Shell = shell, ProcessId = pid };
            for (int attempt = 0; attempt < 8; ++attempt)
            {
                if (attempt != 0) Thread.Sleep(50);
                layout.IconHost = shell;
                layout.Icons = FindWindowEx(shell, IntPtr.Zero, "SHELLDLL_DefView", null);
                layout.Raised = (GetWindowLong(shell, ExStyle) & NoRedirectionBitmap) != 0;
                if (layout.Raised)
                {
                    if (layout.Icons == IntPtr.Zero) continue;
                    layout.Worker = FindWindowEx(shell, layout.Icons, "WorkerW", null);
                }
                else
                {
                    if (layout.Icons == IntPtr.Zero)
                    {
                        IntPtr candidate = IntPtr.Zero;
                        while ((candidate = FindWindowEx(IntPtr.Zero, candidate, "WorkerW", null)) != IntPtr.Zero)
                        {
                            if (Pid(candidate) != pid) continue;
                            layout.Icons = FindWindowEx(candidate, IntPtr.Zero, "SHELLDLL_DefView", null);
                            if (layout.Icons != IntPtr.Zero) { layout.IconHost = candidate; break; }
                        }
                    }
                    if (layout.Icons == IntPtr.Zero) continue;
                    layout.Worker = FindWindowEx(IntPtr.Zero, layout.IconHost, "WorkerW", null);
                }
                if (layout.Valid()) return layout;
            }
            throw new InvalidOperationException(HostError);
        }
    }

    private const string HostError = "未找到桌面图标下的背景层，请确认 Windows 资源管理器正在运行，再开启动态壁纸。";
    private Form form;
    private Layers layers;
    private IntPtr handle, display;
    private string device;
    private Rectangle bounds;
    private int style, extended;

    private static uint Pid(IntPtr window)
    {
        return GetWindowThreadProcessId(window, out uint id) == 0 ? 0 : id;
    }

    private bool OwnWindow
    {
        get { return form != null && !form.IsDisposed && form.IsHandleCreated && form.Handle == handle && IsWindow(handle); }
    }

    internal bool IsAttached
    {
        get
        {
            if (!OwnWindow) return false;
            var screen = Screen.PrimaryScreen;
            if (screen == null || screen.DeviceName != device || screen.Bounds != bounds ||
                !IsWindowVisible(handle) || GetParent(handle) != layers.Parent ||
                !layers.Valid() || display != MonitorFromPoint(Point.Empty, 1) ||
                !GetWindowRect(handle, out Rect r) ||
                Rectangle.FromLTRB(r.Left, r.Top, r.Right, r.Bottom) != bounds) return false;
            // 新版桌面中星海位于图标和系统背景之间。
            if (!layers.Raised) return true;
            return GetWindow(handle, 3) == layers.Icons &&
                FindWindowEx(layers.Shell, handle, "WorkerW", null) == layers.Worker;
        }
    }

    internal void Attach(Form window)
    {
        if (form != null) throw new InvalidOperationException("请先停止当前动态壁纸。");
        try
        {
            var host = Layers.Find();
            var screen = Screen.PrimaryScreen;
            bounds = screen.Bounds;
            device = screen.DeviceName;
            display = MonitorFromPoint(Point.Empty, 1);
            handle = window.Handle;
            style = GetWindowLong(handle, Style);
            extended = GetWindowLong(handle, ExStyle);
            form = window;
            layers = host;
            SetWindowLong(handle, Style, (style & ~Popup) | Child);
            SetWindowLong(handle, ExStyle, extended | NoActivate | Transparent | (host.Raised ? Layered : 0));
            if ((GetWindowLong(handle, Style) & (Child | Popup)) != Child ||
                (host.Raised && !SetLayeredWindowAttributes(handle, 0, 255, 2)))
                throw new InvalidOperationException(HostError);
            SetParent(handle, host.Parent);
            var origin = bounds.Location;
            if (GetParent(handle) != host.Parent || !ScreenToClient(host.Parent, ref origin))
                throw new InvalidOperationException(HostError);
            if (!window.Visible) window.Show();
            if (!OwnWindow || !SetWindowPos(handle, host.Raised ? host.Icons : IntPtr.Zero,
                origin.X, origin.Y, bounds.Width, bounds.Height, 0x10 | 0x20 | 0x40) || !IsAttached)
                throw new InvalidOperationException(HostError);
        }
        catch (Exception e)
        {
            Detach();
            throw new InvalidOperationException(HostError, e);
        }
    }

    internal void Detach()
    {
        bool owned = OwnWindow;
        form = null;
        layers = null;
        if (!owned) return;
        // 宿主随后关闭并释放这个窗口。先隐藏，避免在桌面上闪出独立窗口。
        ShowWindow(handle, 0);
        SetParent(handle, IntPtr.Zero);
        SetWindowLong(handle, Style, style & ~Visible);
        SetWindowLong(handle, ExStyle, extended);
    }

    public void Dispose() { Detach(); }

    private const int Style = -16, ExStyle = -20, Child = 0x40000000, Popup = unchecked((int)0x80000000),
        Visible = 0x10000000, Layered = 0x80000, NoRedirectionBitmap = 0x200000, Transparent = 0x20,
        NoActivate = 0x08000000;
    [StructLayout(LayoutKind.Sequential)] private struct Rect { public int Left, Top, Right, Bottom; }

    [DllImport("user32.dll")] private static extern IntPtr GetShellWindow();
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint id);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string type, string title);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr SendMessageTimeout(IntPtr window, uint message, IntPtr wParam, IntPtr lParam, uint flags, uint timeout, out IntPtr result);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowLong(IntPtr window, int index);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int SetWindowLong(IntPtr window, int index, int style);
    [DllImport("user32.dll")] private static extern IntPtr GetWindow(IntPtr window, uint cmd);
    [DllImport("user32.dll")] private static extern IntPtr GetParent(IntPtr window);
    [DllImport("user32.dll")] private static extern IntPtr SetParent(IntPtr window, IntPtr parent);
    [DllImport("user32.dll")] private static extern bool IsWindow(IntPtr window);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(IntPtr window, out Rect rect);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr window, IntPtr after, int x, int y, int w, int h, uint flags);
    [DllImport("user32.dll")] private static extern bool SetLayeredWindowAttributes(IntPtr window, uint color, byte alpha, uint flags);
    [DllImport("user32.dll")] private static extern bool ShowWindow(IntPtr window, int command);
    [DllImport("user32.dll")] private static extern bool ScreenToClient(IntPtr window, ref Point point);
    [DllImport("user32.dll")] private static extern IntPtr MonitorFromPoint(Point point, uint flags);
}
