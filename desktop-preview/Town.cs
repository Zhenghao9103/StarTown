using System;
using System.IO;
using System.Drawing;
using System.Windows.Forms;
using System.Runtime.InteropServices;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

sealed class Town : Form {
#if LIVE
    const string Caption = "本机控制台";
    static string Origin;
#else
    const string Caption = "本地模拟预览";
    const string Origin = "https://preview.h3.invalid/";
#endif
    static readonly string Folder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "H3TownPreview");
    static readonly string BoundsFile = Path.Combine(Folder, "bounds.txt");
    readonly WebView2 view = new WebView2();
    readonly NotifyIcon tray = new NotifyIcon();
    readonly ToolTip tips = new ToolTip();
    readonly Button pin;
    readonly int edge, bar;
    readonly float scale;

    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr h, int attribute, ref int value, int size);
    [STAThread] static void Main(string[] args) {
#if LIVE
        int port;
        if(args.Length!=1 || !int.TryParse(args[0],out port) || port<1 || port>65535) {
            MessageBox.Show("请从项目目录的 启动星轨小镇.pyw 打开本机控制台。");
            return;
        }
        Origin="http://127.0.0.1:"+port+"/";
#endif
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        Directory.CreateDirectory(Folder);
        Application.Run(new Town());
    }

    int Px(int n) { return (int)Math.Round(n * scale); }
    Button CaptionButton(string text, string hint, int column, EventHandler click) {
        var b = new Button {Text=text, AccessibleName=hint, ForeColor=Color.White,
            FlatStyle=FlatStyle.Flat, Size=new Size(Px(62), bar-Px(8)), Top=Px(4),
            Left=ClientSize.Width-edge-Px(62)*column, Anchor=AnchorStyles.Top|AnchorStyles.Right,
            Cursor=Cursors.Hand, TabStop=false};
        b.FlatAppearance.BorderSize=0;
        b.FlatAppearance.MouseOverBackColor=column==1?Color.Firebrick:Color.FromArgb(56,91,116);
        b.Click+=click;
        tips.SetToolTip(b,hint);
        Controls.Add(b);
        return b;
    }
    Town() {
        using (var g=CreateGraphics()) scale=g.DpiX/96f;
        AutoScaleMode=AutoScaleMode.None;
        Text="星轨小镇 · "+Caption;
        FormBorderStyle=FormBorderStyle.None;
        Font=new Font("Microsoft YaHei UI",9f);
        BackColor=Color.FromArgb(28,52,76);
        DoubleBuffered=true;
        edge=Px(5); bar=Px(36);
        StartPosition=FormStartPosition.Manual;
        var area=Screen.PrimaryScreen.WorkingArea;
        MinimumSize=new Size(Px(720),Px(480));
        var w=Math.Min(Px(1130),area.Width-Px(32));
        var h=Math.Min(Px(710),area.Height-Px(32));
        Bounds=new Rectangle(area.Left+(area.Width-w)/2,area.Top+(area.Height-h)/2,w,h);
        if (File.Exists(BoundsFile)) {
            var values=File.ReadAllText(BoundsFile).Split(',');
            int x,y,width,height;
            if(values.Length==4 && int.TryParse(values[0],out x) && int.TryParse(values[1],out y)
                && int.TryParse(values[2],out width) && int.TryParse(values[3],out height)) {
                var saved=new Rectangle(x,y,width,height);
                if(Screen.FromRectangle(saved).WorkingArea.Contains(saved)) Bounds=saved;
            }
        }
        Padding=new Padding(edge,bar,edge,edge);
        view.Dock=DockStyle.Fill;
        view.DefaultBackgroundColor=Color.FromArgb(237,244,244);
        Controls.Add(view);
        CaptionButton("×","关闭预览",1,delegate {Close();});
        CaptionButton("—","收起到托盘",2,delegate {Hide();tray.Visible=true;});
        pin=CaptionButton("置顶","切换置顶",3,delegate {TogglePin();});
        tray.Icon=SystemIcons.Application;
        tray.Text=Text+" · 单击恢复";
        tray.MouseClick+=(s,e)=>{if(e.Button==MouseButtons.Left) RestoreWindow();};
        tray.ContextMenuStrip=new ContextMenuStrip();
        tray.ContextMenuStrip.Items.Add("显示小镇",null,delegate{RestoreWindow();});
        tray.ContextMenuStrip.Items.Add("退出预览",null,delegate{Close();});
        FormClosed+=delegate {
            tray.Visible=false;tray.Dispose();tips.Dispose();
            if(WindowState==FormWindowState.Normal)
                File.WriteAllText(BoundsFile,String.Join(",",Left,Top,Width,Height));
        };
        Shown+=LoadPage;
    }
    void TogglePin() {
        TopMost=!TopMost;
        pin.Text=TopMost?"已置顶":"置顶";
        pin.BackColor=TopMost?Color.Teal:BackColor;
    }
    void RestoreWindow() { Show(); Activate(); tray.Visible=false; }
    protected override void OnPaint(PaintEventArgs e) {
        base.OnPaint(e);
        TextRenderer.DrawText(e.Graphics,"✦   星轨小镇     /     "+Caption,Font,
            new Rectangle(Px(14),0,Width-Px(215),bar),Color.FromArgb(255,225,155),
            TextFormatFlags.Left|TextFormatFlags.VerticalCenter);
    }
    protected override void WndProc(ref Message m) {
        base.WndProc(ref m);
        if(m.Msg!=0x84 || edge==0) return;
        var p=PointToClient(new Point(m.LParam.ToInt32()));
        bool l=p.X<edge, r=p.X>=ClientSize.Width-edge;
        int hit=p.Y<edge?(l?13:r?14:12):p.Y>=ClientSize.Height-edge?(l?16:r?17:15):
            l?10:r?11:p.Y<bar?2:1;
        m.Result=(IntPtr)hit;
    }
    async void LoadPage(object sender, EventArgs args) {
        try {
            int round=2;
            DwmSetWindowAttribute(Handle,33,ref round,4);
            var web=Path.GetFullPath(Path.Combine(Application.StartupPath,"..","..","web"));
            if(!File.Exists(Path.Combine(web,"index.html"))) throw new IOException("找不到小镇页面");
            var env=await CoreWebView2Environment.CreateAsync(null,Path.Combine(Folder,"WebView"));
            await view.EnsureCoreWebView2Async(env);
            var core=view.CoreWebView2;
#if LIVE
            core.NavigationStarting+=(s,e)=>{e.Cancel=e.Uri!=Origin;};
#else
            core.SetVirtualHostNameToFolderMapping("preview.h3.invalid",web,CoreWebView2HostResourceAccessKind.DenyCors);
            core.NavigationStarting+=(s,e)=>{e.Cancel=!e.Uri.StartsWith(Origin+"index.html?mock=1",StringComparison.Ordinal);};
#endif
            core.NewWindowRequested+=(s,e)=>{e.Handled=true;};
            core.Settings.AreDefaultContextMenusEnabled=false;
            core.Settings.IsStatusBarEnabled=false;
#if LIVE
            core.Navigate(Origin);
#else
            core.Navigate(Origin+"index.html?mock=1");
#endif
        } catch(Exception ex) {
            if(!IsDisposed) { MessageBox.Show(this,ex.Message,Text); Close(); }
        }
    }
}
