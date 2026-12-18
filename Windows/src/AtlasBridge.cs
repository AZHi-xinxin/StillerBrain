using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;
using System.Collections.Concurrent;

// The only ST transport is this process' private pipe. Requests stay ordered.
internal sealed class AtlasBridge : IDisposable
{
    private readonly BlockingCollection<string> requests = new BlockingCollection<string>(32);
    private readonly Action<string> post;
    private readonly object gate = new object();
    private Process process;
    private volatile bool closed;
    private const string Error = "{\"action\":\"start\",\"state\":\"locked\",\"error\":\"连接服务未能启动。请将压缩包完整解压，检查 bridge 目录后重新打开。\"}";

    internal AtlasBridge(Action<string> send)
    {
        post = send;
        new Thread(Serve) { IsBackground = true, Name = "AtlasSync" }.Start();
    }

    internal void Request(string json)
    {
        if (closed) return;
        if (json.Length > 16384 || json.IndexOfAny(new[]{'\r','\n'}) >= 0 || !requests.TryAdd(json))
            post("{\"action\":\"start\",\"state\":\"locked\",\"error\":\"请缩短输入或稍后重试。\"}");
    }

    private void Serve()
    {
        StreamWriter writer = null;
        foreach (string request in requests.GetConsumingEnumerable())
        {
            if (closed) return;
            try
            {
                Process child;
                lock (gate)
                {
                    if (closed) return;
                    if (process == null)
                    {
                        string dir = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "bridge");
                        var info = new ProcessStartInfo(Path.Combine(dir, "python.exe"), "-I -B -u worker.py")
                        {
                            WorkingDirectory = dir, UseShellExecute = false, CreateNoWindow = true,
                            RedirectStandardInput = true, RedirectStandardOutput = true,
                            StandardOutputEncoding = new UTF8Encoding(false)
                        };
                        process = Process.Start(info);
                        writer = new StreamWriter(process.StandardInput.BaseStream,new UTF8Encoding(false)){AutoFlush = true, NewLine="\n"};
                    }
                    child = process;
                }
                writer.WriteLine(request);
                string reply = child.StandardOutput.ReadLine();
                if (reply == null) throw new EndOfStreamException();
                if (reply != "null" && !closed) post(reply);
            }
            catch (Exception) {
                Stop();
                if (!closed) post(Error);
            }
        }
    }

    private void Stop()
    {
        lock (gate)
        {
            if (process == null) return;
            try { if (!process.HasExited) process.Kill(); } catch (Exception) { }
            process.Dispose();
            process = null;
        }
    }

    public void Dispose()
    {
        closed = true;
        requests.CompleteAdding();
        Stop();
    }
}
