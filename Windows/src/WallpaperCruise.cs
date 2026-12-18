using System;
using System.Collections;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Web.Script.Serialization;
using Fields = System.Collections.Generic.Dictionary<string, object>;

// Both windows contain only our local WebView2 documents. The wallpaper gets
// numerical snapshots and, on request, one authorised line for the current stop.
internal sealed class WallpaperCruise
{
    private readonly JavaScriptSerializer json = new JavaScriptSerializer {
        MaxJsonLength = 8000000, RecursionLimit = 10
    };
    private long epoch, pending;
    private int count, threshold;
    private bool captions, idle;
    internal bool PollIdle { get { return threshold > 0; } }

    [StructLayout(LayoutKind.Sequential)]
    private struct LastInput { internal uint size, time; }

    [DllImport("user32.dll")]
    private static extern bool GetLastInputInfo(ref LastInput value);

    // Both times are DWORD tick counts. Handle wrap, and defer playback if
    // Windows reports a non-monotonic timestamp just ahead of the current tick.
    internal static int Elapsed(uint now, uint last)
    {
        uint ms = unchecked(now - last);
        return ms > int.MaxValue ? -1 : (int)(ms / 1000);
    }

    internal static int InputSeconds()
    {
        try
        {
            var data = new LastInput { size=(uint)Marshal.SizeOf(typeof(LastInput)) };
            return GetLastInputInfo(ref data) ? Elapsed(unchecked((uint)Environment.TickCount), data.time) : -1;
        }
        catch (DllNotFoundException) { return -1; }
        catch (EntryPointNotFoundException) { return -1; }
    }

    internal void IdleSeconds(int value)
    {
        idle = threshold == 0 || value >= threshold;
        if (!idle) pending = 0;
    }

    internal void Reset()
    {
        epoch = pending = 0;
        count = threshold = 0;
        idle = captions = false;
    }

    private static long Number(object value)
    {
        if (value is int) return (int)value;
        if (value is long) return (long)value;
        return -1;
    }

    private static long Read(Fields data,string name)
    {
        object value;
        return data.TryGetValue(name,out value) ? Number(value) : -1;
    }

    private static bool Id(long value) { return value > 0 && value <= 9007199254740991L; }
    private static bool Instant(object value) { return value==null || (Number(value)>=0 && Number(value)<=253402271999999L); }
    private static bool Brightness(object value)
    {
        if (!(value is int || value is long || value is decimal || value is double)) return false;
        var n=Convert.ToDouble(value,CultureInfo.InvariantCulture);
        return n>=0 && n<=5;
    }

    private static bool Rows(object value, bool stars)
    {
        if (stars && value==null) return true;
        var rows = value as IList;
        if (rows==null || rows.Count>50000) return false;
        foreach(var item in rows)
        {
            var row=item as IList;
            if (row==null || row.Count!=(stars?3:2) || !Instant(row[1])) return false;
            if (stars ? (Number(row[0])<0 || Number(row[0])>3 || Number(row[2])<0 || Number(row[2])>=50000)
                      : !Instant(row[0])) return false;
        }
        return true;
    }

    internal string Frame(string raw)
    {
        var data=json.DeserializeObject(raw) as Fields;
        if (data==null) throw new ArgumentException();
        var lens=Read(data,"lens");
        if (Read(data,"demo")<0 || Read(data,"demo")>50000 || Read(data,"quality")<0 || Read(data,"quality")>3 ||
            (lens!=0 && lens!=13 && lens!=1 && lens!=2) ||
            !Brightness(data["color"]) || !Brightness(data["light"]) ||
            !Rows(data["stars"],true) || !Rows(data["trails"],false))
            throw new ArgumentException();
        object setting;
        if (data.TryGetValue("cruise",out setting))
        {
            var config=setting as Fields;
            if (config==null || config.Count!=4 || data.Count!=8 || !(config["captions"] is bool))
                throw new ArgumentException();
            long mode=Read(config,"mode"), delay=Read(config,"idle"), next=Read(config,"epoch");
            if (mode<0 || mode>2 || !Id(next) ||
                (delay!=0 && delay!=60 && delay!=180 && delay!=300 && delay!=600)) throw new ArgumentException();
            count = (data["stars"] as IList)?.Count ?? 0;
            captions = mode==2 && count>0 && (bool)config["captions"];
            if (next!=epoch || mode==0 || delay!=threshold || !captions) pending=0;
            epoch=next;
            threshold=mode==0 ? 0 : (int)delay;
            idle=threshold==0;
        }
        else
        {
            if (data.Count!=7) throw new ArgumentException();
            Reset();
        }
        // Re-encode the validated object so each field is emitted only once.
        return json.Serialize(data);
    }

    private Fields Current(string raw)
    {
        if (!captions || !idle || raw.Length>2048) return null;
        Fields data;
        try { data=json.DeserializeObject(raw) as Fields; }
        catch (Exception) { return null; }
        if (data==null || data.Count!=3 || Read(data,"epoch")!=epoch || !Id(Read(data,"ticket"))) return null;
        return data;
    }

    internal string Request(string raw)
    {
        var data=Current(raw);
        if (data==null) return null;
        long index=Read(data,"index");
        if (index<0 || index>=count) return null;
        pending=Read(data,"ticket");
        return json.Serialize(new {epoch,index,ticket=pending});
    }

    internal string Caption(string raw)
    {
        var data=Current(raw);
        object value;
        if (data==null || Read(data,"ticket")!=pending || !data.TryGetValue("text",out value)) return null;
        string text=value as string;
        if (text==null || text.Length>256) return null;
        int points=0;
        for (int i=0;i<text.Length;i++)
        {
            if (++points>128) return null;
            if (char.IsSurrogatePair(text,i)) i++;
            else if (char.IsSurrogate(text,i)) return null;
        }
        pending=0;
        return json.Serialize(new {epoch,ticket=Read(data,"ticket"),text});
    }
}
