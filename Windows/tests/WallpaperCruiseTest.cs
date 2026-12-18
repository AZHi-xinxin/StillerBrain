using System;
using System.Linq;
using System.Web.Script.Serialization;

internal static class WallpaperCruiseTest
{
    private static int checks;
    private static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    private static void Check(bool ok, string label)
    {
        if (!ok) throw new Exception(label);
        checks++;
    }

    private static string Frame(int mode=2, int idle=0, bool captions=true, long epoch=74)
    {
        var stars=new[] {new object[] {2, 1234567890000L, 0}, new object[] {1, null, 1}};
        var trails=new[] {new object[] {1234567890000L, 1234567891000L}};
        return Json.Serialize(new {stars, trails, demo=10000, lens=13, quality=2, color=0.8, light=1.1,
            cruise=new {mode,idle,captions,epoch}});
    }

    private static string Request(long epoch=74,int index=0,long ticket=1)
    {
        return Json.Serialize(new {epoch,index,ticket});
    }

    private static string Caption(string text="山海", long epoch=74, long ticket=1)
    {
        return Json.Serialize(new {epoch,ticket,text});
    }

    private static void Invalid(string raw, string label)
    {
        try { new WallpaperCruise().Frame(raw); }
        catch (ArgumentException) { checks++; return; }
        throw new Exception(label);
    }

    private static void Main()
    {
        var wall=new WallpaperCruise();
        string old=Json.Serialize(new {stars=(object)null, trails=new int[0], demo=9,
            lens=0, quality=0, color=1, light=1});
        Check(!wall.PollIdle && wall.Request(Request())==null, "初始状态");
        Check(wall.Frame(old).Length>0 && !wall.PollIdle, "旧帧");
        Check(WallpaperCruise.Elapsed(1001,1)==1, "秒");
        Check(WallpaperCruise.Elapsed(900,0xffffff9cU)==1, "计时器回绕");
        Check(WallpaperCruise.Elapsed(500,502)==-1, "无效时间");
        foreach(var after in new[] {60,180,300,600})
        {
            wall.Frame(Frame(idle:after));
            Check(wall.PollIdle && wall.Request(Request())==null,"等候采样");
            wall.IdleSeconds(-1);
            Check(wall.Request(Request())==null,"计时失败");
            wall.IdleSeconds(after-1);
            Check(wall.Request(Request())==null,"临界点前");
            wall.IdleSeconds(after);
            Check(wall.Request(Request())!=null,"闲置达标");
            wall.IdleSeconds(0);
            Check(wall.Caption(Caption())==null,"恢复操作时忽略过期摘要");
            wall.IdleSeconds(after);
            Check(wall.Caption(Caption())==null,"新一轮闲置不接受旧回复");
        }
        wall.Frame(Frame(mode:0,idle:60));
        Check(!wall.PollIdle && wall.Request(Request())==null, "安静模式");
        wall.Frame(Frame(mode:1));
        Check(wall.Request(Request())==null, "星际漫游");
        wall.Frame(Frame(captions:false));
        Check(wall.Request(Request())==null, "未开启字幕");
        wall.Frame(Frame());
        Check(wall.Caption(Caption())==null,"未请求");
        foreach(var req in new[] {"", "[]", "null","{",Request(epoch:73), Request(index:2), Request(index:-1),
            Request(ticket:0), Request(ticket:9007199254740992L), Request().Replace(":1}",":true}"),
            Request().Replace("}",",\"key\":\"extra\"}")})
            Check(wall.Request(req)==null,"无效请求");
        Check(wall.Request(Request(index:1))!=null,"第二颗星");
        Check(wall.Caption(Caption(epoch:73))==null,"不同代");
        Check(wall.Caption(Caption(ticket:2))==null,"不同票据");
        Check(wall.Caption(Caption().Replace("}",",\"key\":\"extra\"}"))==null,"额外字段");
        var unicode=String.Concat(Enumerable.Repeat("🌟",128));
        Check(wall.Caption(Caption(unicode+"星"))==null,"超长");
        Check(wall.Caption(Caption(unicode))!=null,"128 个 Unicode 码点");
        Check(wall.Caption(Caption())==null,"票据仅一次");
        wall.Request(Request(ticket:3));
        wall.Request(Request(ticket:4));
        Check(wall.Caption(Caption(ticket:3))==null,"已换星");
        var line="新行\n\"\\ </script> 句号。";
        var parsed=Json.Deserialize<System.Collections.Generic.Dictionary<string,object>>(
            wall.Caption(Caption(line,ticket:4)));
        Check((string)parsed["text"]==line,"文字保真");
        wall.Request(Request());
        wall.Frame(Frame(captions:false));
        Check(wall.Caption(Caption())==null,"已撤销");
        wall.Frame(Frame());
        wall.Request(Request());
        wall.Reset();
        Check(wall.Caption(Caption())==null && !wall.PollIdle,"停止");
        Invalid(Frame(mode:4),"错误模式");
        Invalid(Frame(idle:6),"错误闲置值");
        Invalid(Frame(epoch:0),"错误代");
        Invalid(Frame().Replace("1234567890000","\"extra\""),"星点夹带文字");
        Invalid(Frame().Replace("\"demo\":10000","\"demo\":10000,\"key\":\"extra\""),"额外隐私字段");
        Console.WriteLine("Wallpaper cruise: "+checks+" checks passed");
    }
}
