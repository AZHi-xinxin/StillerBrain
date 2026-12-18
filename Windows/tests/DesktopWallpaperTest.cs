using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Linq;

// 与 src/DesktopWallpaper.cs 一同编译。只使用独立临时目录和模拟的 Windows 图片设置。
internal static class DesktopWallpaperTest
{
    private sealed class Pictures : DesktopWallpaper.IPictures
    {
        internal string Monitor = "主屏 A", Current;
        internal int Writes, Reads;
        internal Action OnCheck;
        internal bool IgnoreWrite;
        public bool SingleDesktop { get; set; } = true;
        public DesktopWallpaper.Picture Read()
        {
            if (++Reads == 2) OnCheck?.Invoke();
            return new DesktopWallpaper.Picture(Monitor, Current);
        }

        public void Set(string monitor, string path)
        {
            if (monitor != Monitor || !File.Exists(path)) throw new Exception("错误的屏幕或图片");
            ++Writes;
            if (!IgnoreWrite) Current = path;
        }

        public void Dispose() { }
    }

    private static int checks;
    private static void Check(bool ok, string name)
    {
        if (!ok) throw new Exception(name);
        ++checks;
    }

    private static void Rejected(Action action, string name)
    {
        try { action(); }
        catch (InvalidOperationException e) { Check(e.Message.Length > 0, name); return; }
        throw new Exception(name);
    }

    private static byte[] Frame(int width)
    {
        using (var image = new Bitmap(width, 2))
        using (var stream = new MemoryStream())
        {
            image.Save(stream, ImageFormat.Jpeg);
            return stream.ToArray();
        }
    }

    private static void Main()
    {
        string root = Directory.CreateDirectory(Path.Combine(Path.GetTempPath(), "壁纸测试 " + Guid.NewGuid())).FullName;
        try
        {
            var original = Path.Combine(root, "原图 一.jpg");
            var other = Path.Combine(root, "原图 二.jpg");
            var jpeg = Frame(64);
            File.WriteAllBytes(original, Frame(6));
            File.WriteAllBytes(other, Frame(12));
            var desktop = new Pictures { Current = original };
            var wall = new DesktopWallpaper(root, () => desktop);
            Check(!wall.IsAttached && !wall.CanRestore && desktop.Writes == 0, "首次启动");
            Rejected(() => wall.SetStill(null), "缺少图片");
            Rejected(() => wall.SetStill(new byte[] { 255, 216, 1, 2, 255, 217 }), "不完整的 JPEG");
            Rejected(() => wall.SetStill(Frame(3841)), "超出长边");
            Rejected(wall.Restore, "未设置时恢复");
            Check(desktop.Writes == 0, "无效操作保持原设置");
            wall.SetStill(jpeg);
            var first = desktop.Current;
            Check(first != original && File.ReadAllBytes(first).SequenceEqual(jpeg) && wall.CanRestore, "保存图片");
            wall.SetStill(Frame(3840));
            var second = desktop.Current;
            Check(!File.Exists(first) && !File.Exists(first + ".previous"), "单桌面释放已替换图片");
            wall.Dispose();
            Check(first != second && second == desktop.Current, "关闭后保留壁纸");
            wall = new DesktopWallpaper(root, () => desktop);
            Check(wall.CanRestore, "重开后读取恢复记录");
            desktop.Monitor = "另一块屏幕";
            Check(!wall.CanRestore, "主屏改变");
            Rejected(wall.Restore, "另一块屏幕即使使用同图也不恢复");
            desktop.Monitor = "主屏 A";
            desktop.Current = other;
            Rejected(wall.Restore, "用户另换壁纸");
            Check(!wall.CanRestore && desktop.Current == other && desktop.Writes == 2, "保留新选择");
            desktop.Current = second;
            desktop.SingleDesktop = false;
            wall.Restore();
            Check(File.Exists(second) && File.Exists(second + ".previous"), "保留其他屏幕可能引用的图片");
            desktop.SingleDesktop = true;
            Check(desktop.Current == original && !wall.CanRestore, "连续设置后恢复最初的图片");
            desktop.Current = other;
            wall.SetStill(jpeg);
            File.Delete(other);
            Check(!wall.CanRestore, "原图丢失");
            Rejected(wall.Restore, "原图丢失时保留当前背景");
            File.WriteAllBytes(other, Frame(12));
            wall.Restore();
            Check(desktop.Current == other, "重建后可恢复新基线");
            int writes = desktop.Writes;
            int files = Directory.GetFiles(Path.Combine(root, "wallpaper")).Length;
            desktop.Reads = 0;
            desktop.OnCheck = () => desktop.Current = original;
            Rejected(() => wall.SetStill(jpeg), "写入前用户切换背景");
            Check(desktop.Current == original && desktop.Writes == writes, "冲突时未调用设置");
            Check(Directory.GetFiles(Path.Combine(root, "wallpaper")).Length == files, "冲突时回收暂存图片");
            desktop.OnCheck = null;
            wall.SetStill(jpeg);
            desktop.Reads = 0;
            desktop.OnCheck = () => desktop.Monitor = "主屏 B";
            Rejected(wall.Restore, "恢复前用户切换主屏");
            Check(desktop.Writes == writes + 1, "冲突时未调用恢复");
            desktop.OnCheck = null;
            desktop.Monitor = "主屏 A";
            desktop.IgnoreWrite = true;
            Rejected(wall.Restore, "Windows 设置后读回不一致");
            Check(wall.CanRestore, "写入未生效时保留恢复记录");
            File.WriteAllText(desktop.Current + ".previous", "记录损坏");
            Check(!wall.CanRestore, "恢复记录损坏");
            Rejected(wall.Restore, "损坏记录不写入桌面");
            wall.Dispose();
            Console.WriteLine("DesktopWallpaperTest: " + checks + " passed");
        }
        finally { Directory.Delete(root, true); }
    }
}
