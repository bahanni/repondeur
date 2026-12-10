// Repondeur Mirror — duplique UNE fenetre sur un autre ecran.
// Ne touche pas aux parametres d'affichage de Windows.
//
// Usage : RepondeurMirror.exe  ["bout du titre de la fenetre"]  [/fs]
//   /fs  =  demarre directement en plein ecran sur l'ecran secondaire
//
// Dans la fenetre : clic droit = menu, F11 ou double-clic = plein ecran,
// Echap = sortir du plein ecran.

using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace RepondeurMirror
{
    static class Native
    {
        public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

        [DllImport("user32.dll")]
        public static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        public static extern int GetWindowText(IntPtr hWnd, StringBuilder s, int n);
        [DllImport("user32.dll")]
        public static extern int GetWindowTextLength(IntPtr hWnd);
        [DllImport("user32.dll")]
        public static extern bool IsWindowVisible(IntPtr hWnd);
        [DllImport("user32.dll")]
        public static extern bool IsIconic(IntPtr hWnd);
        [DllImport("user32.dll")]
        public static extern bool IsWindow(IntPtr hWnd);
        [DllImport("user32.dll")]
        public static extern bool GetWindowRect(IntPtr hWnd, out RECT r);
        [DllImport("user32.dll")]
        public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdc, uint flags);
        [DllImport("user32.dll")]
        public static extern IntPtr GetAncestor(IntPtr hWnd, uint flags);
        [DllImport("user32.dll")]
        public static extern bool SetProcessDPIAware();
        [DllImport("dwmapi.dll")]
        public static extern int DwmGetWindowAttribute(IntPtr hWnd, int attr, out RECT v, int size);

        [StructLayout(LayoutKind.Sequential)]
        public struct RECT { public int Left, Top, Right, Bottom; }

        public const uint PW_RENDERFULLCONTENT = 0x00000002;
        public const int DWMWA_EXTENDED_FRAME_BOUNDS = 9;
        public const uint GA_ROOT = 2;
    }

    class WinEntry
    {
        public IntPtr Handle;
        public string Title;
        public override string ToString() { return Title; }
    }

    class MirrorForm : Form
    {
        const int MinimumZoom = 50;
        const int MaximumZoom = 300;
        const int ZoomStep = 10;

        IntPtr source = IntPtr.Zero;
        string sourceTitle = "";
        int mode = 0;                 // 0 = copie de la fenetre, 1 = copie de la zone d'ecran
        bool autoSwitched = false;
        int blackStreak = 0;
        Bitmap frame;
        Timer timer;
        Timer seek;             // cherche la fenetre source tant qu'elle n'est pas ouverte
        int seekTries = 0;
        bool fullscreen = false;
        bool stretch = false;         // remplir l'ecran, sans garder les proportions
        int zoomPercent = 100;
        FlowLayoutPanel zoomControls;
        HScrollBar hScroll;           // barres de defilement : visibles quand l'image
        VScrollBar vScroll;           // depasse de la fenetre (zoom, image plus grande)
        Rectangle savedBounds;
        FormBorderStyle savedStyle;
        string pendingTitle;
        bool startFullscreen;

        public MirrorForm(string pendingTitle, bool startFullscreen)
        {
            this.pendingTitle = pendingTitle;
            this.startFullscreen = startFullscreen;

            Text = "Repondeur Mirror — clic droit pour choisir la fenetre";
            BackColor = Color.Black;
            Width = 1100;
            Height = 700;
            StartPosition = FormStartPosition.Manual;
            DoubleBuffered = true;
            KeyPreview = true;

            // s'ouvre sur l'ecran secondaire s'il y en a un
            Screen target = Screen.PrimaryScreen;
            foreach (Screen s in Screen.AllScreens)
                if (!s.Primary) { target = s; break; }
            Location = new Point(
                target.WorkingArea.X + (target.WorkingArea.Width - Width) / 2,
                target.WorkingArea.Y + (target.WorkingArea.Height - Height) / 2);

            BuildMenu();
            BuildZoomControls();
            BuildScrollbars();
            LayoutScrollbars();

            timer = new Timer();
            timer.Interval = 40;          // 25 images par seconde
            timer.Tick += delegate { Grab(); };
            timer.Start();

            KeyDown += OnKey;
            DoubleClick += delegate { ToggleFullscreen(); };
            Shown += delegate
            {
                if (!string.IsNullOrEmpty(this.pendingTitle)) PickByTitle(this.pendingTitle);
                MoveToOppositeScreen();
                if (this.startFullscreen && !fullscreen) ToggleFullscreen();

                // La fenetre source n'est pas encore ouverte : on l'attend, 3 minutes au plus.
                if (source == IntPtr.Zero && !string.IsNullOrEmpty(this.pendingTitle))
                {
                    Text = "Repondeur Mirror — j'attends la fenetre \"" + this.pendingTitle + "\"...";
                    seek = new Timer();
                    seek.Interval = 1000;
                    seek.Tick += delegate
                    {
                        seekTries++;
                        if (source != IntPtr.Zero || seekTries > 180)
                        {
                            seek.Stop();
                            if (source == IntPtr.Zero) UpdateTitle();
                            return;
                        }
                        PickByTitle(this.pendingTitle);
                    };
                    seek.Start();
                }
            };
        }

        void BuildZoomControls()
        {
            zoomControls = new FlowLayoutPanel
            {
                BackColor = Color.FromArgb(32, 32, 32),
                Size = new Size(114, 34),
                Location = new Point(ClientSize.Width - 124, 10),
                WrapContents = false,
                ContextMenuStrip = this.ContextMenuStrip
            };
            Button zoomOut = new Button { Text = "−", AccessibleName = "Réduire le zoom", Size = new Size(28, 28), BackColor = SystemColors.Control };
            Button zoomIn = new Button { Text = "+", AccessibleName = "Agrandir le zoom", Size = new Size(28, 28), BackColor = SystemColors.Control };
            Label zoomLevel = new Label
            {
                Text = "100 %",
                ForeColor = Color.White,
                TextAlign = ContentAlignment.MiddleCenter,
                Size = new Size(40, 28),
                AccessibleName = "Niveau de zoom"
            };

            Action<int> changeZoom = delegate(int amount)
            {
                zoomPercent = Math.Max(MinimumZoom, Math.Min(MaximumZoom, zoomPercent + amount));
                zoomLevel.Text = zoomPercent + " %";
                zoomOut.Enabled = zoomPercent > MinimumZoom;
                zoomIn.Enabled = zoomPercent < MaximumZoom;
                RefreshView();
            };
            zoomOut.Click += delegate { changeZoom(-ZoomStep); };
            zoomIn.Click += delegate { changeZoom(ZoomStep); };
            zoomControls.Controls.Add(zoomOut);
            zoomControls.Controls.Add(zoomLevel);
            zoomControls.Controls.Add(zoomIn);
            Controls.Add(zoomControls);
        }

        void BuildScrollbars()
        {
            hScroll = new HScrollBar { Visible = false, TabStop = false };
            vScroll = new VScrollBar { Visible = false, TabStop = false };
            hScroll.ValueChanged += delegate { Invalidate(); };
            vScroll.ValueChanged += delegate { Invalidate(); };
            Controls.Add(hScroll);
            Controls.Add(vScroll);
        }

        // Taille de l'image une fois mise a l'echelle et zoomee.
        void ScaledSize(out int dw, out int dh)
        {
            dw = 0; dh = 0;
            if (frame == null) return;

            double width = ClientSize.Width;
            double height = ClientSize.Height;
            if (!stretch)
            {
                // mise a l'echelle en gardant les proportions
                double fit = Math.Min(width / frame.Width, height / frame.Height);
                width = frame.Width * fit;
                height = frame.Height * fit;
            }
            double zoom = zoomPercent / 100.0;
            dw = Math.Max(1, (int)(width * zoom));
            dh = Math.Max(1, (int)(height * zoom));
        }

        // Les barres apparaissent des que l'image depasse de la fenetre, et se
        // posent par-dessus l'image : aucun pixel ne devient inaccessible.
        void LayoutScrollbars()
        {
            if (hScroll == null || vScroll == null) return;

            int cw = ClientSize.Width, ch = ClientSize.Height;
            int dw, dh;
            ScaledSize(out dw, out dh);

            bool needH = dw > cw, needV = dh > ch;
            int sbw = vScroll.Width, sbh = hScroll.Height;

            Rectangle hBounds = new Rectangle(0, ch - sbh, Math.Max(1, cw - (needV ? sbw : 0)), sbh);
            Rectangle vBounds = new Rectangle(cw - sbw, 0, sbw, Math.Max(1, ch - (needH ? sbh : 0)));

            if (needH)
            {
                Tune(hScroll, dw, cw);
                if (hScroll.Bounds != hBounds) hScroll.Bounds = hBounds;
            }
            else if (hScroll.Value != 0) hScroll.Value = 0;

            if (needV)
            {
                Tune(vScroll, dh, ch);
                if (vScroll.Bounds != vBounds) vScroll.Bounds = vBounds;
            }
            else if (vScroll.Value != 0) vScroll.Value = 0;

            if (hScroll.Visible != needH) hScroll.Visible = needH;
            if (vScroll.Visible != needV) vScroll.Visible = needV;

            // les boutons de zoom se decalent pour ne pas passer sous la barre de droite
            Point zoomAt = new Point(cw - zoomControls.Width - 10 - (needV ? sbw : 0), 10);
            if (zoomControls.Location != zoomAt) zoomControls.Location = zoomAt;
        }

        // content = taille de l'image, viewport = ce qui tient dans la fenetre
        static void Tune(ScrollBar bar, int content, int viewport)
        {
            int limit = Math.Max(0, content - viewport);
            if (bar.Value > limit) bar.Value = limit;      // toujours valide : on descend
            bar.LargeChange = 1;                           // evite un etat transitoire invalide
            bar.Maximum = Math.Max(0, content - 1);
            bar.LargeChange = Math.Max(1, Math.Min(viewport, bar.Maximum + 1));
            bar.SmallChange = Math.Max(1, viewport / 10);
        }

        void RefreshView()
        {
            LayoutScrollbars();
            Invalidate();
        }

        protected override void OnClientSizeChanged(EventArgs e)
        {
            base.OnClientSizeChanged(e);
            LayoutScrollbars();
        }

        protected override void OnMouseWheel(MouseEventArgs e)
        {
            base.OnMouseWheel(e);
            bool horizontal = (ModifierKeys & Keys.Shift) == Keys.Shift || (!vScroll.Visible && hScroll.Visible);
            ScrollBar bar = horizontal ? (ScrollBar)hScroll : vScroll;
            if (!bar.Visible) return;

            int limit = Math.Max(0, bar.Maximum - bar.LargeChange + 1);
            int step = Math.Max(1, bar.LargeChange / 4);
            int v = bar.Value - Math.Sign(e.Delta) * step;
            bar.Value = Math.Max(0, Math.Min(limit, v));
        }

        void BuildMenu()
        {
            ContextMenuStrip menu = new ContextMenuStrip();

            ToolStripMenuItem pick = new ToolStripMenuItem("Choisir la fenetre a dupliquer");
            menu.Items.Add(pick);
            menu.Items.Add(new ToolStripSeparator());

            ToolStripMenuItem mWin = new ToolStripMenuItem("Mode : copie de la fenetre");
            ToolStripMenuItem mScr = new ToolStripMenuItem("Mode : copie de la zone d'ecran");
            mWin.Click += delegate { mode = 0; autoSwitched = false; blackStreak = 0; UpdateTitle(); };
            mScr.Click += delegate { mode = 1; autoSwitched = false; UpdateTitle(); };
            menu.Items.Add(mWin);
            menu.Items.Add(mScr);
            menu.Items.Add(new ToolStripSeparator());

            ToolStripMenuItem top = new ToolStripMenuItem("Toujours au premier plan");
            top.Click += delegate { TopMost = !TopMost; top.Checked = TopMost; };
            menu.Items.Add(top);

            ToolStripMenuItem fs = new ToolStripMenuItem("Plein ecran  (F11 ou double-clic)");
            fs.Click += delegate { ToggleFullscreen(); };
            menu.Items.Add(fs);

            ToolStripMenuItem fill = new ToolStripMenuItem("Remplir tout l'ecran  (deforme un peu)");
            fill.Click += delegate { stretch = !stretch; fill.Checked = stretch; RefreshView(); };
            menu.Items.Add(fill);

            ToolStripMenuItem other = new ToolStripMenuItem("Envoyer le miroir sur l'autre ecran");
            other.Click += delegate { ForceOtherScreen(); };
            menu.Items.Add(other);

            ToolStripMenuItem fps = new ToolStripMenuItem("Fluidite");
            foreach (int v in new int[] { 10, 15, 25, 50 })
            {
                int val = v;
                ToolStripMenuItem it = new ToolStripMenuItem(val + " images/s");
                it.Click += delegate { timer.Interval = Math.Max(1, 1000 / val); };
                fps.DropDownItems.Add(it);
            }
            menu.Items.Add(fps);
            menu.Items.Add(new ToolStripSeparator());

            ToolStripMenuItem quit = new ToolStripMenuItem("Quitter");
            quit.Click += delegate { Close(); };
            menu.Items.Add(quit);

            // la liste des fenetres est reconstruite a chaque ouverture du menu
            menu.Opening += delegate
            {
                pick.DropDownItems.Clear();
                foreach (WinEntry w in ListWindows())
                {
                    WinEntry e = w;
                    ToolStripMenuItem it = new ToolStripMenuItem(e.Title);
                    it.Click += delegate { Select(e.Handle, e.Title); };
                    pick.DropDownItems.Add(it);
                }
                if (pick.DropDownItems.Count == 0)
                    pick.DropDownItems.Add(new ToolStripMenuItem("(aucune fenetre trouvee)"));
                mWin.Checked = (mode == 0);
                mScr.Checked = (mode == 1);
                fill.Checked = stretch;
                top.Checked = TopMost;
            };

            ContextMenuStrip = menu;
        }

        List<WinEntry> ListWindows()
        {
            List<WinEntry> list = new List<WinEntry>();
            IntPtr self = Handle;
            Native.EnumWindows(delegate (IntPtr h, IntPtr p)
            {
                if (h == self) return true;
                if (!Native.IsWindowVisible(h)) return true;
                if (Native.GetAncestor(h, Native.GA_ROOT) != h) return true;
                int len = Native.GetWindowTextLength(h);
                if (len <= 0) return true;
                StringBuilder sb = new StringBuilder(len + 2);
                Native.GetWindowText(h, sb, sb.Capacity);
                string t = sb.ToString().Trim();
                if (t.Length == 0) return true;
                if (t == "Program Manager" || t == "Windows Input Experience") return true;
                Native.RECT r;
                if (!Native.GetWindowRect(h, out r)) return true;
                if (r.Right - r.Left < 120 || r.Bottom - r.Top < 80) return true;
                list.Add(new WinEntry { Handle = h, Title = t });
                return true;
            }, IntPtr.Zero);
            return list;
        }

        void PickByTitle(string needle)
        {
            foreach (WinEntry w in ListWindows())
                if (w.Title.IndexOf(needle, StringComparison.OrdinalIgnoreCase) >= 0)
                { Select(w.Handle, w.Title); return; }
        }

        void Select(IntPtr h, string title)
        {
            source = h;
            sourceTitle = title;
            blackStreak = 0;
            autoSwitched = false;
            if (frame != null) { frame.Dispose(); frame = null; }
            UpdateTitle();
            MoveToOppositeScreen();
        }

        Screen SourceScreen()
        {
            if (source == IntPtr.Zero) return null;
            Native.RECT r;
            int size = Marshal.SizeOf(typeof(Native.RECT));
            if (Native.DwmGetWindowAttribute(source, Native.DWMWA_EXTENDED_FRAME_BOUNDS, out r, size) != 0)
                if (!Native.GetWindowRect(source, out r)) return null;
            int w = Math.Max(1, r.Right - r.Left), h = Math.Max(1, r.Bottom - r.Top);
            return Screen.FromRectangle(new Rectangle(r.Left, r.Top, w, h));
        }

        // Le miroir ne doit jamais rester sur le meme ecran que la fenetre source.
        void MoveToOppositeScreen()
        {
            if (Screen.AllScreens.Length < 2) return;
            Screen src = SourceScreen();
            if (src == null) return;
            if (!src.Equals(Screen.FromControl(this))) return;
            ForceOtherScreen();
        }

        void ForceOtherScreen()
        {
            if (Screen.AllScreens.Length < 2) return;
            Screen src = SourceScreen();
            Screen avoid = (src != null) ? src : Screen.FromControl(this);
            foreach (Screen s in Screen.AllScreens)
                if (!s.Equals(avoid)) { PlaceOn(s); return; }
        }

        void PlaceOn(Screen s)
        {
            bool wasFs = fullscreen;
            if (fullscreen) ToggleFullscreen();
            Rectangle wa = s.WorkingArea;
            int w = Math.Min(Math.Max(Width, 600), wa.Width - 40);
            int h = Math.Min(Math.Max(Height, 400), wa.Height - 40);
            Bounds = new Rectangle(wa.X + (wa.Width - w) / 2, wa.Y + (wa.Height - h) / 2, w, h);
            savedBounds = Bounds;
            if (wasFs) ToggleFullscreen();
        }

        void UpdateTitle()
        {
            string m = (mode == 0 ? "fenetre" : "zone d'ecran") + (autoSwitched ? ", bascule auto" : "");
            Text = (source == IntPtr.Zero)
                ? "Repondeur Mirror — clic droit pour choisir la fenetre"
                : "Repondeur Mirror — " + sourceTitle + "  [" + m + "]";
        }

        void Grab()
        {
            if (source == IntPtr.Zero) return;
            if (!Native.IsWindow(source))
            {
                source = IntPtr.Zero;
                if (frame != null) { frame.Dispose(); frame = null; }
                UpdateTitle();
                RefreshView();
                return;
            }
            if (Native.IsIconic(source)) return;

            Native.RECT r;
            int size = Marshal.SizeOf(typeof(Native.RECT));
            if (Native.DwmGetWindowAttribute(source, Native.DWMWA_EXTENDED_FRAME_BOUNDS, out r, size) != 0)
                if (!Native.GetWindowRect(source, out r)) return;

            int w = r.Right - r.Left, h = r.Bottom - r.Top;
            if (w <= 0 || h <= 0) return;

            if (frame == null || frame.Width != w || frame.Height != h)
            {
                if (frame != null) frame.Dispose();
                frame = new Bitmap(w, h, PixelFormat.Format32bppArgb);
                LayoutScrollbars();        // la taille de l'image a change
            }

            using (Graphics g = Graphics.FromImage(frame))
            {
                if (mode == 0)
                {
                    IntPtr hdc = g.GetHdc();
                    try { Native.PrintWindow(source, hdc, Native.PW_RENDERFULLCONTENT); }
                    finally { g.ReleaseHdc(hdc); }
                }
                else
                {
                    try { g.CopyFromScreen(r.Left, r.Top, 0, 0, new Size(w, h), CopyPixelOperation.SourceCopy); }
                    catch { }
                }
            }

            // Certaines fenetres accelerees par le GPU renvoient une image noire :
            // on bascule alors tout seul sur la copie de la zone d'ecran.
            if (mode == 0 && !autoSwitched)
            {
                if (LooksBlank(frame)) blackStreak++; else blackStreak = 0;
                if (blackStreak >= 8)
                {
                    mode = 1; autoSwitched = true; blackStreak = 0; UpdateTitle();
                }
            }

            Invalidate();
        }

        static bool LooksBlank(Bitmap b)
        {
            try
            {
                for (int i = 1; i <= 3; i++)
                    for (int j = 1; j <= 3; j++)
                    {
                        Color c = b.GetPixel(b.Width * i / 4, b.Height * j / 4);
                        if (c.R > 12 || c.G > 12 || c.B > 12) return false;
                    }
                return true;
            }
            catch { return false; }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.Clear(Color.Black);

            if (frame == null)
            {
                string msg = "Clic droit  ->  Choisir la fenetre a dupliquer\n\n"
                           + "F11 ou double-clic = plein ecran     Echap = sortir\n"
                           + "Clic droit -> Remplir tout l'ecran : enleve les bandes noires\n\n"
                           + "Les parametres d'affichage de Windows ne sont pas modifies.";
                using (Font f = new Font("Segoe UI", 12f))
                using (StringFormat sf = new StringFormat())
                {
                    sf.Alignment = StringAlignment.Center;
                    sf.LineAlignment = StringAlignment.Center;
                    g.DrawString(msg, f, Brushes.Gainsboro, ClientRectangle, sf);
                }
                return;
            }

            int dw, dh;
            ScaledSize(out dw, out dh);

            // centre ce qui tient, sinon decale selon les barres de defilement
            int x = (dw > ClientSize.Width) ? -hScroll.Value : (ClientSize.Width - dw) / 2;
            int y = (dh > ClientSize.Height) ? -vScroll.Value : (ClientSize.Height - dh) / 2;
            Rectangle dest = new Rectangle(x, y, dw, dh);

            g.InterpolationMode = InterpolationMode.Bilinear;
            g.PixelOffsetMode = PixelOffsetMode.Half;
            lock (frame) { g.DrawImage(frame, dest); }
        }

        void OnKey(object sender, KeyEventArgs e)
        {
            if (e.KeyCode == Keys.F11) ToggleFullscreen();
            else if (e.KeyCode == Keys.Escape && fullscreen) ToggleFullscreen();
            else if (e.KeyCode == Keys.F && e.Control) { stretch = !stretch; RefreshView(); }
        }

        void ToggleFullscreen()
        {
            if (!fullscreen)
            {
                savedBounds = Bounds;
                savedStyle = FormBorderStyle;
                FormBorderStyle = FormBorderStyle.None;
                Bounds = Screen.FromControl(this).Bounds;
                fullscreen = true;
            }
            else
            {
                FormBorderStyle = savedStyle;
                Bounds = savedBounds;
                fullscreen = false;
            }
        }

        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            if (timer != null) timer.Stop();
            if (seek != null) seek.Stop();
            if (frame != null) frame.Dispose();
            base.OnFormClosed(e);
        }

        [STAThread]
        static void Main(string[] args)
        {
            try { Native.SetProcessDPIAware(); } catch { }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            string title = null;
            bool fs = false;
            foreach (string a in args)
            {
                string s = (a == null) ? "" : a.Trim();
                if (s.Equals("/fs", StringComparison.OrdinalIgnoreCase)
                 || s.Equals("-fs", StringComparison.OrdinalIgnoreCase)
                 || s.Equals("--fullscreen", StringComparison.OrdinalIgnoreCase)) fs = true;
                else if (title == null && s.Length > 0) title = s;
            }

            Application.Run(new MirrorForm(title, fs));
        }
    }
}
